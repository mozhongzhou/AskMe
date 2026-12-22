#!/usr/bin/env node
// P2-03B round 3 auto-sync proof: Panel visible (bringToFront heartbeat) during real Hermes analysis; observe DOM auto-update without reload.
import { spawn } from "child_process";
import fs from "fs"; import os from "os"; import path from "path";
import { fileURLToPath } from "url";
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.resolve(__dirname, "..", "..");
function arg(name, def = null) { const i = process.argv.indexOf(name); return i >= 0 ? process.argv[i + 1] : def; }
const TASK_ID = arg("--task-id");
const WORKSPACE_ID = arg("--workspace-id");
const OUT_DIR = arg("--out-dir");
const SCREENSHOTS = arg("--screenshots") || path.join(OUT_DIR, "screenshots");
const TEMPLATE = arg("--prompt-template");
const ANSWER_FILE = arg("--answer-file");
const HERMES = arg("--hermes") || process.env.HERMES_BIN || "hermes";
const RAW = fs.readFileSync(ANSWER_FILE, "utf8").trim();
const RAW1 = fs.readFileSync(arg("--raw1-file"), "utf8").trim();
const RAW2 = fs.readFileSync(arg("--raw2-file"), "utf8").trim();
const PAIR = process.env.ASKME_PAIR_CODE;
const EDGE = process.env.EDGE_PATH || "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe";
for (const [k, v] of Object.entries({ TASK_ID, WORKSPACE_ID, OUT_DIR, TEMPLATE, ANSWER_FILE, PAIR })) if (!v) { console.error("missing: " + k); process.exit(2); }
const PROFILE = path.join(os.tmpdir(), "askme-p2b-r3-" + process.pid);
fs.rmSync(PROFILE, { recursive: true, force: true }); fs.mkdirSync(PROFILE, { recursive: true });
fs.mkdirSync(SCREENSHOTS, { recursive: true });
const DEBUG_PORT = 20100 + (process.pid % 90);
const sleep = ms => new Promise(r => setTimeout(r, ms));
const results = [];
function check(name, cond, detail = "") { results.push({ name, ok: !!cond, detail }); if (!cond) throw new Error("FAILED: " + name + (detail ? " · " + detail : "")); }
function parseHermesStream(file) {
  const events = [];
  for (const line of fs.readFileSync(file, "utf8").split(/\r?\n/)) { if (!line.trim()) continue; try { events.push(JSON.parse(line)); } catch (e) {} }
  const toolUses = events.filter(e => e.type === "tool_use").map(e => ({ name: e.name, input: e.input, tool_call_id: e.tool_call_id }));
  const toolResults = events.filter(e => e.type === "tool_result").map(e => ({ name: e.name, is_error: e.is_error, tool_call_id: e.tool_call_id, output: typeof e.output === "string" ? e.output : JSON.stringify(e.output) }));
  const sys = events.find(e => e.type === "system") || {};
  const result = events.filter(e => e.type === "result").slice(-1)[0] || {};
  let commitOk = false;
  for (const u of toolUses) {
    if (u.name === "mcp__askme__askme_commit_analysis" || u.name === "askme_commit_analysis") {
      const r = toolResults.find(x => x.tool_call_id === u.tool_call_id);
      if (r && r.is_error === false && /\"ok\"\s*:\s*true|\\\"ok\\\":true|"ok": true|\\\"ok\\\": true/.test(r.output)) commitOk = true;
    }
  }
  return { sessionId: sys.session_id || result.session_id || null, exitCode: result.exit_code ?? null, finalText: result.text || "", toolUses, toolResults, commitOk, durationMs: result.duration_ms };
}
(async () => {
  let ws;
  const edge = spawn(EDGE, ["--headless=new", `--remote-debugging-port=${DEBUG_PORT}`, `--user-data-dir=${PROFILE}`, "--no-first-run", "--no-default-browser-check", "--disable-gpu", "--hide-scrollbars", "--window-size=2200,1260", "about:blank"], { stdio: "ignore" });
  try {
    let targets = null;
    for (let i = 0; i < 150; i++) { try { const r = await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/list`); targets = await r.json(); if (targets.some(t => t.type === "page")) break; } catch (e) {} await sleep(150); }
    if (!targets) throw new Error("Edge not ready");
    const page = targets.find(t => t.type === "page");
    ws = new WebSocket(page.webSocketDebuggerUrl);
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
    let nextId = 1; const pending = new Map();
    ws.onmessage = ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { const { resolve, reject } = pending.get(m.id); pending.delete(m.id); if (m.error) reject(new Error(JSON.stringify(m.error))); else resolve(m.result); } };
    const send = (method, params = {}) => new Promise((resolve, reject) => { const id = nextId++; pending.set(id, { resolve, reject }); ws.send(JSON.stringify({ id, method, params })); });
    const evalJs = async expression => { const r = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true }); if (r.exceptionDetails) throw new Error("JS exception: " + JSON.stringify(r.exceptionDetails)); return r.result.value; };
    const waitFor = async (expr, timeout = 25000) => { const t0 = Date.now(); while (Date.now() - t0 < timeout) { try { if (await evalJs(expr)) return; } catch (e) {} await sleep(150); } throw new Error("waitFor timeout: " + expr); };
    const shot = async name => { await send("Page.bringToFront").catch(() => {}); await sleep(350); const r = await send("Page.captureScreenshot", { format: "png", fromSurface: true, captureBeyondViewport: false }); fs.writeFileSync(path.join(SCREENSHOTS, name), Buffer.from(r.data, "base64")); };
    const getPanel = async (suffix = "") => evalJs(`(async () => { const r = await fetch('/api/v1/panel/tasks/' + encodeURIComponent(${JSON.stringify(TASK_ID)}) + ${JSON.stringify(suffix)}); return await r.json(); })()`);
    const nodeCounts = async () => evalJs(`(() => { const m = {}; for (const n of document.querySelectorAll('#nodes-layer .node')) { const t = n.getAttribute('data-type'); m[t] = (m[t] || 0) + 1; } return m; })()`);
    await send("Page.enable"); await send("Runtime.enable");
    await send("Emulation.setDeviceMetricsOverride", { width: 2200, height: 1260, deviceScaleFactor: 1.5, mobile: false });
    await send("Page.bringToFront").catch(() => {});
    await send("Page.navigate", { url: "http://127.0.0.1:18741/#task=" + encodeURIComponent(TASK_ID) });
    await waitFor("document.readyState === 'complete'");
    await waitFor("document.getElementById('pair-view') && !document.getElementById('pair-view').hidden");
    await evalJs(`(() => { const i = document.getElementById('pair-code'); i.value = ${JSON.stringify(PAIR)}; i.dispatchEvent(new Event('input', {bubbles:true})); document.querySelector('#pair-form button[type=submit]').click(); return true; })()`);
    await waitFor("document.getElementById('workbench') && !document.getElementById('workbench').hidden");
    await waitFor("document.getElementById('task-title').textContent.includes('设计一个个人 AI 知识管理系统')");
    await waitFor("document.querySelectorAll('#action-body .cand-row').length >= 3 && !document.querySelector('.waiting-card')");
    const d8 = await getPanel("");
    check("round3 starts at revision 8 READY_FOR_SELECTION", d8.task.revision === 8 && d8.turn.state === "READY_FOR_SELECTION" && d8.task.task_id === TASK_ID, JSON.stringify({rev: d8.task.revision, turn: d8.turn.state}));
    // Select first candidate via Panel UI -> rev9.
    await evalJs(`(() => { const rows=[...document.querySelectorAll('#action-body .cand-row')]; const cb=rows[0].querySelector('input[type=checkbox]'); cb.click(); const btn=[...document.querySelectorAll('#action-body button')].find(b=>b.textContent.includes('选择并开始')); btn.click(); return true; })()`);
    await waitFor("document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"].is-current').length === 1 && !!document.getElementById('answer-free-text')");
    const d9 = await getPanel("");
    check("round3 candidate selected -> revision 9 QUESTION_ACTIVE", d9.task.revision === 9 && d9.turn.state === "QUESTION_ACTIVE" && d9.task.current_question, JSON.stringify({rev: d9.task.revision, turn: d9.turn.state}));
    // Answer via Panel UI.
    await evalJs(`(() => { const ta=document.getElementById('answer-free-text'); ta.value=${JSON.stringify(RAW)}; ta.dispatchEvent(new Event('input',{bubbles:true})); return true; })()`);
    await waitFor("document.querySelector('[data-action=\"submit-free\"]').disabled === false");
    await evalJs("document.querySelector('[data-action=\"submit-free\"]').click()");
    await waitFor("!!document.querySelector('.waiting-card') && document.querySelectorAll('#nodes-layer .node[data-type=\"Answer\"]').length === 3");
    const d10 = await getPanel(""); const g10 = await getPanel("/graph"); const c10 = await getPanel("/context");
    const pending10 = d10.task.pending_analysis || {};
    check("round3 Panel answer -> revision 10 ANALYSIS_PENDING", d10.task.revision === 10 && d10.turn.state === "ANALYSIS_PENDING" && pending10.status === "ANALYSIS_PENDING", JSON.stringify({rev: d10.task.revision, turn: d10.turn.state, pending: pending10.status}));
    check("round3 third Answer is PANEL_USER and raw hidden", !JSON.stringify(g10).includes(RAW) && !JSON.stringify(d10).includes(RAW) && !JSON.stringify(c10).includes(RAW) && (g10.nodes || []).filter(n => n.type === "Answer").length === 3, JSON.stringify({counts: await nodeCounts()}));
    const handoff = await evalJs("document.getElementById('handoff-text') ? document.getElementById('handoff-text').value : ''");
    check("round3 handoff has rev10/pending id/no raw", handoff.includes("当前 revision: 10") && handoff.includes("pending_analysis_id: " + (pending10.analysis_id || "")) && !handoff.includes(RAW) && !handoff.includes(RAW1) && !handoff.includes(RAW2));
    await shot("06-round3-panel-waiting.png");
    fs.writeFileSync(path.join(OUT_DIR, "handoff_round3_from_panel.txt"), handoff);
    const template = fs.readFileSync(TEMPLATE, "utf8");
    const promptPath = path.join(OUT_DIR, "prompts", "04_host_analysis_round3.txt");
    fs.writeFileSync(promptPath, template.replace("{{HANDOFF}}", handoff));
    const marker = "p2b-r3-before-host-" + Date.now();
    await evalJs(`window.__p2bMarker = ${JSON.stringify(marker)}; true`);
    const streamPath = path.join(OUT_DIR, "transcripts", "06_host_analysis_round3.stream.jsonl");
    const stderrPath = path.join(OUT_DIR, "transcripts", "06_host_analysis_round3.stderr.txt");
    const outFd = fs.openSync(streamPath, "w"); const errFd = fs.openSync(stderrPath, "w");
    const startedAt = Date.now();
    const child = spawn(HERMES, ["chat", "--query-file", promptPath, "--oneshot", "--format", "stream-json", "--max-turns", "45"], { cwd: REPO, env: process.env, stdio: ["ignore", outFd, errFd] });
    let childExit = null; let childSignal = null; let spawnErr = null;
    child.on("error", e => { spawnErr = String(e); });
    const childDone = new Promise(resolve => child.on("close", (code, sig) => { childExit = code; childSignal = sig; resolve(); }));
    let autoUpdateMs = null; let visibilityAtUpdate = null; let markerOk = false; let hiddenSeen = false; const samples = []; let lastKey = "";
    while (childExit === null && Date.now() - startedAt < 330000) {
      await sleep(450);
      await send("Page.bringToFront").catch(() => {});
      try {
        const s = await evalJs(`(() => { const m={}; for (const n of document.querySelectorAll('#nodes-layer .node')) { const t=n.getAttribute('data-type'); m[t]=(m[t]||0)+1; } return {visibility:document.visibilityState,hidden:document.hidden,markerOk:window.__p2bMarker===${JSON.stringify(marker)},counts:m,waiting:!!document.querySelector('.waiting-card'),candRows:document.querySelectorAll('#action-body .cand-row').length}; })()`);
        if (s.hidden) hiddenSeen = true;
        const key = JSON.stringify({c:s.counts,w:s.waiting,r:s.candRows,h:s.hidden});
        if (key !== lastKey) { samples.push({t_ms:Date.now()-startedAt,...s}); lastKey=key; }
        if (s.markerOk && (s.counts.Analysis || 0) >= 3 && (s.counts.InfoNode || 0) > 9 && s.candRows >= 2 && !s.waiting) {
          autoUpdateMs = Date.now() - startedAt; visibilityAtUpdate = s.visibility; markerOk = s.markerOk; break;
        }
      } catch (e) {}
    }
    await childDone;
    try { fs.closeSync(outFd); fs.closeSync(errFd); } catch (e) {}
    const parsed = parseHermesStream(streamPath);
    const hermesSummary = { exit_status: childExit, signal: childSignal, spawn_error: spawnErr, duration_ms: parsed.durationMs, session_id: parsed.sessionId, exit_code: parsed.exitCode, commit_ok: parsed.commitOk, tool_sequence: parsed.toolUses.map(u => u.name), tool_results: parsed.toolResults.map(r => ({ name: r.name, is_error: r.is_error, output_head: (r.output || "").slice(0, 300) })), final_text: parsed.finalText, auto_update_ms_after_spawn: autoUpdateMs, visibility_at_auto_update: visibilityAtUpdate, marker_unchanged: markerOk, hidden_seen_during_monitor: hiddenSeen, monitor_samples: samples };
    fs.writeFileSync(path.join(OUT_DIR, "hermes_round3_analysis_run.json"), JSON.stringify(hermesSummary, null, 2));
    check("real Hermes round3 exit 0", childExit === 0 && !spawnErr, `exit=${childExit} err=${spawnErr || ""}`);
    check("real Hermes round3 committed analysis", parsed.commitOk, JSON.stringify(parsed.toolUses.map(u => u.name)));
    check("Panel auto-updated WITHOUT reload during live polling", autoUpdateMs !== null && markerOk === true, JSON.stringify({autoUpdateMs, visibilityAtUpdate, markerOk, hiddenSeen}));
    const d = await getPanel(""); const g = await getPanel("/graph"); const c = await getPanel("/context"); const counts = await nodeCounts();
    const answers = (g.nodes || []).filter(n => n.type === "Answer").map(n => ({ answer_id: n.data.answer_id, origin_type: n.data.origin_type, exit_kind: n.data.exit_kind, analysis_status: n.data.analysis_status }));
    const analyses = (g.nodes || []).filter(n => n.type === "Analysis").map(n => ({ analysis_id: n.data.analysis_id, status: n.data.status, attempt_count: n.data.attempt_count, answer_id: n.data.answer_id, feedback: n.data.feedback, produced_info_node_ids: n.data.produced_info_node_ids }));
    const infoNodes = (g.nodes || []).filter(n => n.type === "InfoNode").map(n => ({ info_node_id: n.data.info_node_id, kind: n.data.kind, content: n.data.content, origin_type: n.data.origin_type, content_form: n.data.content_form, activation_state: n.data.activation_state, sensitivity: n.data.sensitivity, verification: n.data.verification, context_visible: n.data.context_visible }));
    check("round3 final revision 11 READY_FOR_SELECTION same task", d.task.task_id === TASK_ID && d.task.revision === 11 && d.turn.state === "READY_FOR_SELECTION", JSON.stringify({rev: d.task.revision, turn: d.turn.state}));
    check("round3 counts: 3 answers, 3 committed analyses, >=11 infonodes, 4 candidate sets", counts.Answer === 3 && counts.Analysis === 3 && analyses.length === 3 && analyses.every(a => a.status === "COMMITTED") && counts.InfoNode >= 11 && counts.CandidateSet === 4, JSON.stringify({counts, analyses}));
    check("round3 origins: 2 PANEL_USER + 1 HOST_REPORTED_USER_INPUT", answers.length === 3 && answers.filter(a => a.origin_type === "PANEL_USER").length === 2 && answers.filter(a => a.origin_type === "HOST_REPORTED_USER_INPUT").length === 1, JSON.stringify(answers));
    const rawHidden = ![RAW, RAW1, RAW2].some(t => [g, d, c].some(x => JSON.stringify(x).includes(t)));
    check("all synthetic raw answers hidden from Panel graph/detail/context", rawHidden);
    await shot("07-panel-auto-updated-real-model.png");
    const stateAfter = { task_id: TASK_ID, workspace_id: WORKSPACE_ID, revision: d.task.revision, turn: d.turn.state, graph_counts: counts, answers, analyses, info_nodes: infoNodes, candidate_set: d.candidate_set ? { candidate_set_id: d.candidate_set.candidate_set_id, generation_mode: d.candidate_set.generation_mode, candidates: d.candidate_set.candidates.map(x => ({ candidate_id: x.candidate_id, angle_tag: x.angle_tag, text: x.text, status: x.status, why_asked: x.why_asked })) } : null, raw_hidden_in_panel_json: rawHidden, auto_updated_without_reload: autoUpdateMs !== null, auto_update_ms_after_spawn: autoUpdateMs, marker_unchanged: markerOk, visibility_at_update: visibilityAtUpdate };
    fs.writeFileSync(path.join(OUT_DIR, "panel_state_round3_after_analysis.json"), JSON.stringify(stateAfter, null, 2));
    console.log(JSON.stringify({ ok: true, checks: results.length, results, after: stateAfter, hermes: { session_id: hermesSummary.session_id, exit_status: hermesSummary.exit_status, commit_ok: hermesSummary.commit_ok, tool_sequence: hermesSummary.tool_sequence, auto_update_ms_after_spawn: hermesSummary.auto_update_ms_after_spawn, visibility_at_auto_update: hermesSummary.visibility_at_auto_update, marker_unchanged: hermesSummary.marker_unchanged, hidden_seen_during_monitor: hermesSummary.hidden_seen_during_monitor } }, null, 2));
  } catch (err) {
    console.error(JSON.stringify({ ok: false, error: err.message, checks: results }, null, 2)); process.exitCode = 1;
  } finally {
    try { if (ws) ws.close(); } catch (e) {}
    try { edge.kill(); } catch (e) {}
    await sleep(500); try { fs.rmSync(PROFILE, { recursive: true, force: true }); } catch (e) {}
  }
})();
