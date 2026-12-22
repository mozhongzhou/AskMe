#!/usr/bin/env node
// WP-2A-2/WP-2A-4 UI smoke for Unified Interaction: Panel answer -> waiting -> MCP Host simulator -> auto polling -> next candidate -> reload; plus CHOICE/SKIP UI paths.
// No extra npm dependencies. Uses local Edge headless via CDP.
import { spawn, spawnSync } from "child_process";
import fs from "fs";
import os from "os";
import path from "path";
import { fileURLToPath } from "url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO = path.resolve(__dirname, "..", "..");

function arg(name) {
  const i = process.argv.indexOf(name);
  return i >= 0 ? process.argv[i + 1] : null;
}
const URL = arg("--url") || "http://127.0.0.1:18765/";
const PAIR = arg("--pair");
const HOME = arg("--home");
const MAIN_TASK = arg("--main-task-id");
const CHOICE_TASK = arg("--choice-task-id");
const SKIP_TASK = arg("--skip-task-id");
const RAW = arg("--raw-answer") || "我主要管理读书笔记和项目复盘，也想把技术资料关联起来。";
const VERBATIM = arg("--verbatim") || "读书笔记和项目复盘";
const PYTHON = arg("--python") || path.join(REPO, ".venv", "Scripts", "python.exe");
const HELPER = arg("--helper") || path.join(REPO, "tests", "ui", "host_pull_simulator.py");
const SHOTS = arg("--screenshots");
for (const [k, v] of Object.entries({ PAIR, HOME, MAIN_TASK, CHOICE_TASK, SKIP_TASK })) {
  if (!v) { console.error("missing required arg for " + k); process.exit(2); }
}
const EDGE = process.env.EDGE_PATH || "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe";
if (!fs.existsSync(EDGE)) { console.error("Edge not found:", EDGE); process.exit(2); }
const PROFILE = path.join(os.tmpdir(), "askme-ui-unified-" + process.pid);
fs.rmSync(PROFILE, { recursive: true, force: true });
fs.mkdirSync(PROFILE, { recursive: true });
if (SHOTS) fs.mkdirSync(SHOTS, { recursive: true });
const DEBUG_PORT = 19550 + (process.pid % 180);
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
const results = [];
function check(name, cond, detail = "") {
  results.push({ name, ok: !!cond, detail });
  if (!cond) throw new Error("FAILED: " + name + (detail ? " · " + detail : ""));
}

const edge = spawn(EDGE, [
  "--headless=new", `--remote-debugging-port=${DEBUG_PORT}`, `--user-data-dir=${PROFILE}`,
  "--no-first-run", "--no-default-browser-check", "--disable-gpu", "--hide-scrollbars",
  "--window-size=2200,1260", "about:blank",
], { stdio: "ignore" });

(async () => {
  let ws;
  try {
    let targets = null;
    for (let i = 0; i < 150; i++) {
      try {
        const r = await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/list`);
        targets = await r.json();
        if (targets.some(t => t.type === "page")) break;
      } catch (e) { /* waiting */ }
      await sleep(150);
    }
    if (!targets) throw new Error("Edge debug endpoint not ready");
    const page = targets.find(t => t.type === "page");
    ws = new WebSocket(page.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
    let nextId = 1; const pending = new Map();
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && pending.has(msg.id)) {
        const { resolve, reject } = pending.get(msg.id); pending.delete(msg.id);
        if (msg.error) reject(new Error(JSON.stringify(msg.error))); else resolve(msg.result);
      }
    };
    const send = (method, params = {}) => new Promise((resolve, reject) => {
      const id = nextId++; pending.set(id, { resolve, reject });
      ws.send(JSON.stringify({ id, method, params }));
    });
    const evalJs = async (expression) => {
      const r = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
      if (r.exceptionDetails) throw new Error("JS exception: " + JSON.stringify(r.exceptionDetails));
      return r.result.value;
    };
    const waitFor = async (expr, timeout = 20000) => {
      const t0 = Date.now();
      while (Date.now() - t0 < timeout) {
        try { if (await evalJs(expr)) return; } catch (e) { /* retry */ }
        await sleep(120);
      }
      throw new Error("waitFor timeout: " + expr);
    };
    const shot = async (name) => {
      if (!SHOTS) return;
      await sleep(250);
      const r = await send("Page.captureScreenshot", { format: "png", fromSurface: true, captureBeyondViewport: false });
      fs.writeFileSync(path.join(SHOTS, name), Buffer.from(r.data, "base64"));
    };
    const clickTask = async (taskId) => {
      await evalJs(`(() => {
        const el = document.querySelector('.task-item[data-task-id="' + CSS.escape(${JSON.stringify(taskId)}) + '"]');
        if (!el) throw new Error('task nav missing: ' + ${JSON.stringify(taskId)});
        el.click(); return true;
      })()`);
    };
    const typeFree = async (text) => evalJs(`(() => {
      const ta = document.getElementById('answer-free-text');
      if (!ta) throw new Error('answer textarea missing');
      ta.value = ${JSON.stringify(text)};
      ta.dispatchEvent(new Event('input', {bubbles: true}));
      return true;
    })()`);
    const pageTaskInfo = async () => evalJs(`(async () => {
      const id = new URLSearchParams(location.hash.replace(/^#/, '')).get('task');
      const r = await fetch('/api/v1/panel/tasks/' + encodeURIComponent(id));
      const d = await r.json();
      const g = await fetch('/api/v1/panel/tasks/' + encodeURIComponent(id) + '/graph').then(x => x.json());
      const answerNode = g.nodes.find(n => n.type === 'Answer');
      return {
        task_id: d.task.task_id,
        workspace_id: d.task.workspace_id,
        revision: d.task.revision,
        turn: d.turn.state,
        pending_analysis_id: d.task.pending_analysis ? d.task.pending_analysis.analysis_id : null,
        answer_exit_kind: answerNode ? answerNode.data.exit_kind : null,
        answer_origin: answerNode ? answerNode.data.origin_type : null,
        graph_task_id: g.task.task_id,
        graph_revision: g.task.revision,
      };
    })()`);
    const nodeCounts = async () => evalJs(`(() => {
      const m = {};
      for (const n of document.querySelectorAll('#nodes-layer .node')) {
        const t = n.getAttribute('data-type'); m[t] = (m[t] || 0) + 1;
      }
      return m;
    })()`);

    await send("Page.enable"); await send("Runtime.enable");
    await send("Emulation.setDeviceMetricsOverride", { width: 2200, height: 1260, deviceScaleFactor: 1.5, mobile: false });
    await send("Page.bringToFront").catch(() => {});
    const base = URL.endsWith("/") ? URL : URL + "/";
    await send("Page.navigate", { url: base + "#task=" + encodeURIComponent(MAIN_TASK) });
    await waitFor("document.readyState === 'complete'");
    await waitFor("document.getElementById('pair-view') && !document.getElementById('pair-view').hidden");
    await evalJs(`(() => {
      const i = document.getElementById('pair-code'); i.value = ${JSON.stringify(PAIR)};
      i.dispatchEvent(new Event('input', {bubbles:true}));
      document.querySelector('#pair-form button[type=submit]').click();
      return true;
    })()`);
    await waitFor("document.getElementById('workbench') && !document.getElementById('workbench').hidden");
    await waitFor("document.getElementById('task-title').textContent.includes('设计一个个人 AI 知识管理系统')");
    await waitFor("document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"]').length === 1");
    await waitFor("!!document.getElementById('answer-free-text')");
    check("main task starts QUESTION_ACTIVE with current question", await evalJs("document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"].is-current').length === 1"));
    check("current question Inspector shows why_asked", await evalJs("document.getElementById('inspector-body').innerText.includes('为什么问')"));

    // Answer composer controls: FREE, CHOICE, SKIP/UNSURE/DONT_UNDERSTAND.
    const controls = await evalJs(`(() => {
      const ce = document.querySelector('[data-action="submit-choice"]');
      const fe = document.querySelector('[data-action="submit-free"]');
      const exits = [...document.querySelectorAll('.exit-btn')].map(b => b.dataset.exitKind).sort();
      return {
        choiceExists: !!ce, freeExists: !!fe,
        freeDisabled: fe ? fe.disabled : null, choiceDisabled: ce ? ce.disabled : null,
        options: document.querySelectorAll('.choice-row').length,
        exits,
      };
    })()`);
    check("CHOICE controls rendered with real options", controls.choiceExists && controls.options >= 2, JSON.stringify(controls));
    check("FREE textarea submit disabled while empty", controls.freeExists && controls.freeDisabled === true);
    check("exit buttons SKIP/UNSURE/DONT_UNDERSTAND present", JSON.stringify(controls.exits) === JSON.stringify(["DONT_UNDERSTAND", "SKIP", "UNSURE"]), JSON.stringify(controls.exits));
    await evalJs("(() => { const r = document.querySelector('.choice-row input[type=radio]'); r.click(); return true; })()");
    await waitFor("document.querySelector('[data-action=\"submit-choice\"]').disabled === false");
    check("CHOICE submit enabled after selecting a real option", true);
    await typeFree(RAW);
    await waitFor("document.querySelector('[data-action=\"submit-free\"]').disabled === false");
    check("raw answer is visible in textarea for user review before submit", await evalJs(`document.getElementById('answer-free-text').value === ${JSON.stringify(RAW)}`));
    check("raw answer not in Graph/Inspector/body before submit", await evalJs(`!document.body.innerText.includes(${JSON.stringify(RAW)}) || document.getElementById('answer-free-text').value === ${JSON.stringify(RAW)}`));
    await shot("01-panel-answer-composer.png");

    // Submit FREE answer directly from Graph Workbench.
    await evalJs("document.querySelector('[data-action=\"submit-free\"]').click()");
    await waitFor("!!document.querySelector('.waiting-card') && document.querySelectorAll('#nodes-layer .node[data-type=\"Answer\"]').length === 1");
    await waitFor("document.getElementById('action-body').innerText.includes('回答已保存，等待 Host 分析')");
    check("Answer node appears after Panel submit", await evalJs("document.querySelectorAll('#nodes-layer .node[data-type=\"Answer\"]').length === 1"));
    check("waiting panel states analysis not submitted", await evalJs("document.getElementById('action-body').innerText.includes('尚未提交')"));
    check("composer/duplicate answer removed while ANALYSIS_PENDING", await evalJs("!document.querySelector('.answer-textarea') && !document.querySelector('[data-action=\"submit-free\"]')"));
    check("raw answer not in page body after submit", await evalJs(`!document.body.innerText.includes(${JSON.stringify(RAW)})`));
    check("raw answer not in localStorage", await evalJs(`!JSON.stringify(localStorage).includes(${JSON.stringify(RAW)})`));

    const handoff = await evalJs("document.getElementById('handoff-text').value");
    const info = await pageTaskInfo();
    check("same task id after Panel answer", info.task_id === MAIN_TASK && info.graph_task_id === MAIN_TASK, JSON.stringify(info));
    check("task revision incremented and ANALYSIS_PENDING", info.revision === 4 && info.turn === "ANALYSIS_PENDING" && info.graph_revision === 4, JSON.stringify(info));
    check("Answer origin is PANEL_USER", info.answer_origin === "PANEL_USER", JSON.stringify(info));
    for (const needle of [
      "workspace_id:", "task_id:", "当前 revision: 4", "交互状态: ANALYSIS_PENDING",
      "pending_analysis_id: " + info.pending_analysis_id, "重新读取",
      "不会自动唤醒", "不要新建 Task",
    ]) {
      check("handoff contains " + needle, handoff.includes(needle));
    }
    check("handoff contains no raw answer/token/cookie", !handoff.includes(RAW) && !/askme_session|cookie|password/i.test(handoff));
    await evalJs("document.getElementById('copy-handoff-btn').click()");
    await waitFor("!document.getElementById('toast').hidden");
    const copyToast = await evalJs("document.getElementById('toast').textContent");
    check("copy handoff button gives explicit feedback", copyToast.includes("交接说明") || copyToast.includes("复制"), copyToast);
    await shot("02-panel-answer-waiting.png");

    // MCP SDK Host simulator (NOT a real LLM/Hermes test) pulls specified task and commits deterministic delta.
    const helperRun = spawnSync(PYTHON, [
      HELPER, "--home", HOME, "--workspace-id", info.workspace_id, "--task-id", info.task_id,
      "--expected-revision", String(info.revision), "--idempotency-key", "ui-smoke-host-commit-0001",
      "--op-id", "ui-smoke-op-0001", "--verbatim", VERBATIM, "--python", PYTHON,
    ], { encoding: "utf8", cwd: REPO });
    check("MCP Host simulator exited 0", helperRun.status === 0, (helperRun.stdout || "") + (helperRun.stderr || ""));
    const helperOut = JSON.parse((helperRun.stdout || "{}").trim().split(/\r?\n/).filter(Boolean).pop() || "{}");
    check("MCP Host simulator committed analysis for pending answer", helperOut.ok === true && helperOut.analysis_status === "ANALYSIS_COMMITTED" && helperOut.final_turn === "READY_FOR_SELECTION", JSON.stringify(helperOut));

    // Panel polling must auto-discover the Host commit without manual refresh.
    await waitFor(
      "document.querySelectorAll('#nodes-layer .node[data-type=\"Analysis\"]').length === 1 && document.querySelectorAll('#nodes-layer .node[data-type=\"InfoNode\"]').length === 2 && document.querySelectorAll('#action-body .cand-row').length === 3 && !document.querySelector('.waiting-card')",
      30000,
    );
    const infoAfter = await pageTaskInfo();
    check("Panel polling auto-updated same task to revision 5", infoAfter.task_id === MAIN_TASK && infoAfter.revision === 5 && infoAfter.graph_revision === 5 && infoAfter.turn === "READY_FOR_SELECTION", JSON.stringify(infoAfter));
    check("raw answer never appears in Graph DOM after Host analysis", await evalJs(`!document.body.innerText.includes(${JSON.stringify(RAW)})`));
    await shot("03-panel-host-analysis-auto-update.png");

    // Select next-round candidate in Panel.
    await evalJs(`(() => {
      const cbs = [...document.querySelectorAll('#action-body .cand-row input[type=checkbox]')];
      cbs[0].checked = true; cbs[0].dispatchEvent(new Event('change', {bubbles:true}));
      const btn = [...document.querySelectorAll('#action-body button')].find(b => b.textContent.includes('选择并开始'));
      if (!btn) throw new Error('select button missing');
      btn.click(); return true;
    })()`);
    await waitFor("document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"]').length === 2 && document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"].is-current').length === 1 && !!document.getElementById('answer-free-text')");
    check("next-round candidate opens new current question", await evalJs("document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"].is-current').length === 1"));
    check("next question composer allows SKIP/UNSURE/DONT_UNDERSTAND again", await evalJs("['SKIP','UNSURE','DONT_UNDERSTAND'].every(k => !!document.querySelector('[data-exit-kind=\"'+k+'\"]'))"));
    await shot("04-panel-next-round-question.png");

    // Reload keeps same Task/Graph/Question state.
    await send("Page.reload", { ignoreCache: true });
    await waitFor("document.readyState === 'complete'");
    await waitFor("document.getElementById('workbench') && !document.getElementById('workbench').hidden");
    await waitFor("document.getElementById('task-title').textContent.includes('设计一个个人 AI 知识管理系统')");
    await waitFor("document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"]').length === 2 && document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"].is-current').length === 1");
    const reloadCounts = await nodeCounts();
    check("reload keeps same Task graph counts", reloadCounts.Answer === 1 && reloadCounts.Analysis === 1 && reloadCounts.InfoNode === 2 && reloadCounts.CandidateSet === 2 && reloadCounts.Question === 2, JSON.stringify(reloadCounts));
    check("reload shows active question composer and no waiting card", await evalJs("!!document.getElementById('answer-free-text') && !document.querySelector('.waiting-card')"));
    check("reload does not restore raw answer from localStorage", await evalJs(`!JSON.stringify(localStorage).includes(${JSON.stringify(RAW)})`));
    await shot("05-panel-after-reload.png");

    // CHOICE UI path on another task.
    await clickTask(CHOICE_TASK);
    await waitFor("document.getElementById('task-title').textContent.includes('UI CHOICE 任务')");
    await waitFor("document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"].is-current').length === 1 && !!document.querySelector('[data-action=\"submit-choice\"]')");
    const choiceCount = await evalJs("document.querySelectorAll('.choice-row').length");
    check("choice task renders its 2 real options", choiceCount === 2);
    await evalJs("(() => { const rs = document.querySelectorAll('.choice-row input[type=radio]'); rs[1].click(); return true; })()");
    await waitFor("document.querySelector('[data-action=\"submit-choice\"]').disabled === false");
    await evalJs("document.querySelector('[data-action=\"submit-choice\"]').click()");
    await waitFor("!!document.querySelector('.waiting-card') && document.querySelectorAll('#nodes-layer .node[data-type=\"Answer\"]').length === 1");
    const choiceInfo = await pageTaskInfo();
    check("CHOICE UI submission saved exit_kind CHOICE with PANEL_USER", choiceInfo.answer_exit_kind === "CHOICE" && choiceInfo.answer_origin === "PANEL_USER", JSON.stringify(choiceInfo));

    // SKIP UI path on another task (no fake textarea content).
    await clickTask(SKIP_TASK);
    await waitFor("document.getElementById('task-title').textContent.includes('UI SKIP 任务')");
    await waitFor("document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"].is-current').length === 1 && !!document.querySelector('[data-exit-kind=\"SKIP\"]')");
    check("skip task composer offers all three exit buttons without requiring text", await evalJs("['SKIP','UNSURE','DONT_UNDERSTAND'].every(k => !!document.querySelector('[data-exit-kind=\"'+k+'\"]')) && !!document.getElementById('answer-free-text')"));
    await evalJs("document.querySelector('[data-exit-kind=\"SKIP\"]').click()");
    await waitFor("!!document.querySelector('.waiting-card') && document.querySelectorAll('#nodes-layer .node[data-type=\"Answer\"]').length === 1");
    const skipInfo = await pageTaskInfo();
    check("SKIP UI submission saved exit_kind SKIP with PANEL_USER", skipInfo.answer_exit_kind === "SKIP" && skipInfo.answer_origin === "PANEL_USER", JSON.stringify(skipInfo));

    // Switch back to main task: no cross-task state bleed.
    await clickTask(MAIN_TASK);
    await waitFor("document.getElementById('task-title').textContent.includes('设计一个个人 AI 知识管理系统')");
    await waitFor("document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"]').length === 2 && document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"].is-current').length === 1");
    const finalCounts = await nodeCounts();
    check("switching back to main task preserves its graph and no waiting state", finalCounts.Answer === 1 && finalCounts.Analysis === 1 && finalCounts.InfoNode === 2 && finalCounts.CandidateSet === 2 && finalCounts.Question === 2 && await evalJs("!document.querySelector('.waiting-card')"), JSON.stringify(finalCounts));

    console.log(JSON.stringify({ ok: true, checks: results.length, results }, null, 2));
  } catch (err) {
    console.error(JSON.stringify({ ok: false, error: err.message, checks: results }, null, 2));
    process.exitCode = 1;
  } finally {
    try { if (ws) ws.close(); } catch (e) {}
    try { edge.kill(); } catch (e) {}
    await sleep(600);
    try { fs.rmSync(PROFILE, { recursive: true, force: true }); } catch (e) {}
  }
})();
