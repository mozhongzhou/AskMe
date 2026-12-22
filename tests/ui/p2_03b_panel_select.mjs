#!/usr/bin/env node
// P2-03B: open existing real-analysis task in Panel, capture updated graph, select next-round candidate via UI.
import { spawn } from "child_process";
import fs from "fs";
import os from "os";
import path from "path";
import { fileURLToPath } from "url";
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.resolve(__dirname, "..", "..");
function arg(name, def = null) { const i = process.argv.indexOf(name); return i >= 0 ? process.argv[i + 1] : def; }
const TASK_ID = arg("--task-id");
const WORKSPACE_ID = arg("--workspace-id");
const OUT_DIR = arg("--out-dir");
const SCREENSHOTS = arg("--screenshots") || path.join(OUT_DIR, "screenshots");
const ANSWER_FILE = arg("--answer-file");
const PAIR = process.env.ASKME_PAIR_CODE;
const PANEL_URL = arg("--url") || "http://127.0.0.1:18741/";
const EDGE = process.env.EDGE_PATH || "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe";
for (const [k, v] of Object.entries({ TASK_ID, WORKSPACE_ID, OUT_DIR, ANSWER_FILE, PAIR })) {
  if (!v) { console.error("missing: " + k); process.exit(2); }
}
const ANSWER_TEXT = fs.readFileSync(ANSWER_FILE, "utf8").trim();
const PROFILE = path.join(os.tmpdir(), "askme-p2b-sel-" + process.pid);
fs.rmSync(PROFILE, { recursive: true, force: true }); fs.mkdirSync(PROFILE, { recursive: true });
fs.mkdirSync(SCREENSHOTS, { recursive: true });
const DEBUG_PORT = 19900 + (process.pid % 60);
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
const results = [];
function check(name, cond, detail = "") { results.push({ name, ok: !!cond, detail }); if (!cond) throw new Error("FAILED: " + name + (detail ? " · " + detail : "")); }
(async () => {
  let ws;
  const edge = spawn(EDGE, ["--headless=new", `--remote-debugging-port=${DEBUG_PORT}`, `--user-data-dir=${PROFILE}`, "--no-first-run", "--no-default-browser-check", "--disable-gpu", "--hide-scrollbars", "--window-size=2200,1260", "about:blank"], { stdio: "ignore" });
  try {
    let targets = null;
    for (let i = 0; i < 150; i++) {
      try { const r = await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/list`); targets = await r.json(); if (targets.some(t => t.type === "page")) break; } catch (e) {}
      await sleep(150);
    }
    if (!targets) throw new Error("Edge not ready");
    const page = targets.find(t => t.type === "page");
    ws = new WebSocket(page.webSocketDebuggerUrl);
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
    let nextId = 1; const pending = new Map();
    ws.onmessage = (ev) => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { const { resolve, reject } = pending.get(m.id); pending.delete(m.id); if (m.error) reject(new Error(JSON.stringify(m.error))); else resolve(m.result); } };
    const send = (method, params = {}) => new Promise((resolve, reject) => { const id = nextId++; pending.set(id, { resolve, reject }); ws.send(JSON.stringify({ id, method, params })); });
    const evalJs = async (expression) => { const r = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true }); if (r.exceptionDetails) throw new Error("JS exception: " + JSON.stringify(r.exceptionDetails)); return r.result.value; };
    const waitFor = async (expr, timeout = 25000) => { const t0 = Date.now(); while (Date.now() - t0 < timeout) { try { if (await evalJs(expr)) return; } catch (e) {} await sleep(150); } throw new Error("waitFor timeout: " + expr); };
    const shot = async (name) => { await sleep(350); const r = await send("Page.captureScreenshot", { format: "png", fromSurface: true, captureBeyondViewport: false }); fs.writeFileSync(path.join(SCREENSHOTS, name), Buffer.from(r.data, "base64")); };
    const getPanel = async (suffix = "") => evalJs(`(async () => { const r = await fetch('/api/v1/panel/tasks/' + encodeURIComponent(${JSON.stringify(TASK_ID)}) + ${JSON.stringify(suffix)}); return await r.json(); })()`);
    const nodeCounts = async () => evalJs(`(() => { const m = {}; for (const n of document.querySelectorAll('#nodes-layer .node')) { const t = n.getAttribute('data-type'); m[t] = (m[t] || 0) + 1; } return m; })()`);
    await send("Page.enable"); await send("Runtime.enable");
    await send("Emulation.setDeviceMetricsOverride", { width: 2200, height: 1260, deviceScaleFactor: 1.5, mobile: false });
    await send("Page.bringToFront").catch(() => {});
    const base = PANEL_URL.endsWith("/") ? PANEL_URL : PANEL_URL + "/";
    await send("Page.navigate", { url: base + "#task=" + encodeURIComponent(TASK_ID) });
    await waitFor("document.readyState === 'complete'");
    await waitFor("document.getElementById('pair-view') && !document.getElementById('pair-view').hidden");
    await evalJs(`(() => { const i = document.getElementById('pair-code'); i.value = ${JSON.stringify(PAIR)}; i.dispatchEvent(new Event('input', {bubbles:true})); document.querySelector('#pair-form button[type=submit]').click(); return true; })()`);
    await waitFor("document.getElementById('workbench') && !document.getElementById('workbench').hidden");
    await waitFor("document.getElementById('task-title').textContent.includes('设计一个个人 AI 知识管理系统')");
    await waitFor("document.querySelectorAll('#action-body .cand-row').length >= 3 && !document.querySelector('.waiting-card')");
    const d = await getPanel("");
    const g = await getPanel("/graph");
    const c = await getPanel("/context");
    const counts = await nodeCounts();
    check("opened same task at READY_FOR_SELECTION revision 5", d.task.task_id === TASK_ID && d.task.workspace_id === WORKSPACE_ID && d.task.revision === 5 && d.turn.state === "READY_FOR_SELECTION", JSON.stringify({rev: d.task.revision, turn: d.turn.state}));
    check("graph after real Hermes analysis has Analysis/InfoNode/new CandidateSet", counts.Analysis === 1 && counts.InfoNode === 5 && counts.CandidateSet === 2 && counts.Answer === 1 && counts.QuestionCandidate === 6, JSON.stringify(counts));
    check("raw synthetic answer absent from Panel graph/detail/context", !JSON.stringify(g).includes(ANSWER_TEXT) && !JSON.stringify(d).includes(ANSWER_TEXT) && !JSON.stringify(c).includes(ANSWER_TEXT));
    const infoNodes = (g.nodes || []).filter(n => n.type === "InfoNode").map(n => ({ info_node_id: n.data.info_node_id, kind: n.data.kind, content: n.data.content, origin_type: n.data.origin_type, content_form: n.data.content_form, activation_state: n.data.activation_state, sensitivity: n.data.sensitivity, context_visible: n.data.context_visible }));
    const analysis = (g.nodes || []).find(n => n.type === "Analysis");
    const answer = (g.nodes || []).find(n => n.type === "Answer");
    const cs = d.candidate_set;
    await shot("04-panel-after-real-analysis.png");
    const beforeSelect = {
      task_id: TASK_ID, workspace_id: WORKSPACE_ID, revision: d.task.revision, turn: d.turn.state, graph_counts: counts,
      answer: answer ? { answer_id: answer.data.answer_id, origin_type: answer.data.origin_type, exit_kind: answer.data.exit_kind } : null,
      analysis: analysis ? { analysis_id: analysis.data.analysis_id, status: analysis.data.status, attempt_count: analysis.data.attempt_count, feedback: analysis.data.feedback } : null,
      info_nodes: infoNodes,
      candidate_set: cs ? { candidate_set_id: cs.candidate_set_id, generation_mode: cs.generation_mode, candidates: cs.candidates.map(x => ({ candidate_id: x.candidate_id, angle_tag: x.angle_tag, text: x.text, why_asked: x.why_asked, status: x.status })) } : null,
    };
    // Choose first next-round candidate via Panel UI.
    const chosen = await evalJs(`(() => {
      const rows = [...document.querySelectorAll('#action-body .cand-row')];
      if (rows.length < 3) throw new Error('expected 3 candidate rows');
      const row = rows[0]; const cb = row.querySelector('input[type=checkbox]'); cb.click();
      const text = row.querySelector('.cand-text') ? row.querySelector('.cand-text').textContent : row.textContent;
      const btn = [...document.querySelectorAll('#action-body button')].find(b => b.textContent.includes('选择并开始'));
      if (!btn) throw new Error('select button missing'); btn.click();
      return { text };
    })()`);
    await waitFor("document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"]').length === 2 && document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"].is-current').length === 1 && !!document.getElementById('answer-free-text')");
    const d2 = await getPanel(""); const g2 = await getPanel("/graph"); const counts2 = await nodeCounts();
    check("next candidate selected -> revision 6 QUESTION_ACTIVE same task", d2.task.task_id === TASK_ID && d2.task.revision === 6 && d2.turn.state === "QUESTION_ACTIVE" && d2.task.current_question, JSON.stringify({rev: d2.task.revision, turn: d2.turn.state}));
    check("graph after selection has 2 Questions and history retained", counts2.Question === 2 && counts2.Answer === 1 && counts2.Analysis === 1 && counts2.InfoNode === 5 && counts2.CandidateSet === 2, JSON.stringify(counts2));
    await shot("05-panel-next-round-question.png");
    const afterSelect = {
      task_id: TASK_ID, workspace_id: WORKSPACE_ID, revision: d2.task.revision, turn: d2.turn.state,
      current_question: d2.task.current_question ? { question_id: d2.task.current_question.question_id, text: d2.task.current_question.text, options: d2.task.current_question.options || [], why_asked: d2.task.current_question.why_asked } : null,
      chosen_candidate: chosen, graph_counts: counts2,
      question_nodes: (g2.nodes || []).filter(n => n.type === "Question").map(n => ({ question_id: n.data.question_id, text: n.data.text, status: n.data.status, is_current: n.data.is_current })),
    };
    fs.writeFileSync(path.join(OUT_DIR, "panel_state_after_next_question.json"), JSON.stringify({ before_select: beforeSelect, after_select: afterSelect }, null, 2));
    console.log(JSON.stringify({ ok: true, checks: results.length, results, before_select: beforeSelect, after_select: afterSelect }, null, 2));
  } catch (err) {
    console.error(JSON.stringify({ ok: false, error: err.message, checks: results }, null, 2));
    process.exitCode = 1;
  } finally {
    try { if (ws) ws.close(); } catch (e) {}
    try { edge.kill(); } catch (e) {}
    await sleep(500); try { fs.rmSync(PROFILE, { recursive: true, force: true }); } catch (e) {}
  }
})();
