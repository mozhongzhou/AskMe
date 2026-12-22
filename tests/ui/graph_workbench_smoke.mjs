#!/usr/bin/env node
// UI smoke test for AskMe Graph Workbench. Uses local Edge headless via CDP (no extra npm deps).
// Usage: node tests/ui/graph_workbench_smoke.mjs --url http://127.0.0.1:18762/ --pair CODE [--screenshots DIR]
"use strict";
import { spawn } from "child_process";
import fs from "fs";
import os from "os";
import path from "path";

function arg(name) {
  const i = process.argv.indexOf(name);
  return i >= 0 ? process.argv[i + 1] : null;
}
const URL = arg("--url") || "http://127.0.0.1:18762/";
const PAIR = arg("--pair");
const SHOTS = arg("--screenshots");
if (!PAIR) { console.error("usage: --pair CODE [--url URL] [--screenshots DIR]"); process.exit(2); }
const EDGE = process.env.EDGE_PATH || "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe";
if (!fs.existsSync(EDGE)) { console.error("Edge not found:", EDGE); process.exit(2); }
const PROFILE = path.join(os.tmpdir(), "askme-gw-ui-" + process.pid);
fs.rmSync(PROFILE, { recursive: true, force: true });
fs.mkdirSync(PROFILE, { recursive: true });
if (SHOTS) fs.mkdirSync(SHOTS, { recursive: true });
const DEBUG_PORT = 19350 + (process.pid % 200);

const sleep = (ms) => new Promise(r => setTimeout(r, ms));
const results = [];
function check(name, cond, detail = "") {
  results.push({ name, ok: !!cond, detail });
  if (!cond) throw new Error("FAILED: " + name + (detail ? " · " + detail : ""));
}
function ok(name, detail = "") { check(name, true, detail); }

const edge = spawn(EDGE, [
  "--headless=new", `--remote-debugging-port=${DEBUG_PORT}`, `--user-data-dir=${PROFILE}`,
  "--no-first-run", "--no-default-browser-check", "--disable-gpu", "--hide-scrollbars",
  "--window-size=1760,1040", "about:blank",
], { stdio: "ignore" });

(async () => {
  let ws;
  try {
    let targets = null;
    for (let i = 0; i < 120; i++) {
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
    const waitFor = async (expr, timeout = 15000) => {
      const t0 = Date.now();
      while (Date.now() - t0 < timeout) {
        try { if (await evalJs(expr)) return; } catch (e) { /* retry */ }
        await sleep(100);
      }
      throw new Error("waitFor timeout: " + expr);
    };
    const viewport = async (width, height, scale = 1.5) => {
      await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: scale, mobile: false });
    };
    const shot = async (name) => {
      if (!SHOTS) return;
      await sleep(200);
      const r = await send("Page.captureScreenshot", { format: "png", fromSurface: true, captureBeyondViewport: false });
      fs.writeFileSync(path.join(SHOTS, name), Buffer.from(r.data, "base64"));
    };
    const clickNode = async (id) => evalJs(`(() => {
      const el = [...document.querySelectorAll('#nodes-layer .node')].find(n => n.getAttribute('data-node-id') === ${JSON.stringify(id)});
      if (!el) throw new Error('node not found: ' + ${JSON.stringify(id)});
      el.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true}));
      return true;
    })()`);
    const clickToggle = async (id) => evalJs(`(() => {
      const el = [...document.querySelectorAll('#nodes-layer .node')].find(n => n.getAttribute('data-node-id') === ${JSON.stringify(id)});
      if (!el) throw new Error('node not found: ' + ${JSON.stringify(id)});
      const tg = el.querySelector('.node-toggle');
      if (!tg) throw new Error('toggle not found: ' + ${JSON.stringify(id)});
      tg.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true}));
      return true;
    })()`);
    const nodeTypes = async () => evalJs(`(() => {
      const m = {};
      for (const n of document.querySelectorAll('#nodes-layer .node')) {
        const t = n.getAttribute('data-type'); m[t] = (m[t] || 0) + 1;
      }
      return m;
    })()`);

    await send("Page.enable"); await send("Runtime.enable");
    await viewport(2200, 1260, 1.5);
    await send("Page.navigate", { url: URL });
    await waitFor("document.readyState === 'complete'");
    await waitFor("document.getElementById('pair-view') && !document.getElementById('pair-view').hidden");
    await evalJs(`(() => {
      const i = document.getElementById('pair-code'); i.value = ${JSON.stringify(PAIR)};
      i.dispatchEvent(new Event('input', {bubbles:true}));
      document.querySelector('#pair-form button[type=submit]').click();
      return true;
    })()`);
    await waitFor("document.getElementById('workbench') && !document.getElementById('workbench').hidden");
    await waitFor("document.querySelectorAll('#nodes-layer .node').length >= 12");
    await waitFor("document.getElementById('task-title').textContent.includes('设计一个个人 AI 知识管理系统')");

    // 1. Full graph + path + unselected branches + types
    const types = await nodeTypes();
    for (const t of ["TaskRoot", "CandidateSet", "QuestionCandidate", "Question", "Answer", "Analysis", "InfoNode"]) {
      check("graph contains " + t, (types[t] || 0) >= 1, JSON.stringify(types));
    }
    const edgeCount = await evalJs("document.querySelectorAll('#edges-layer .edge').length");
    check("visible edges rendered", edgeCount >= 10, "edges=" + edgeCount);
    const onPathEdges = await evalJs("document.querySelectorAll('#edges-layer .edge.on-path').length");
    const dimEdges = await evalJs("document.querySelectorAll('#edges-layer .edge.branch-dim').length");
    check("current path highlighted", onPathEdges >= 3, "onPathEdges=" + onPathEdges);
    check("unselected branch edges visible and dimmed", dimEdges >= 2, "dimEdges=" + dimEdges);
    const dimCandidates = await evalJs("document.querySelectorAll('#nodes-layer .node[data-type=\"QuestionCandidate\"].branch-dim').length");
    check("unselected candidates remain visible", dimCandidates >= 2, "dimCandidates=" + dimCandidates);
    const currentQ = await evalJs("document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"].is-current').length");
    check("current question marked", currentQ === 1);
    const initialInspector = await evalJs("document.getElementById('inspector-body').innerText");
    check("default inspector is current question with why_asked", initialInspector.includes("为什么问") && initialInspector.includes("这些知识之间"));
    await shot("01-graph-workbench-main-task.png");
    ok("screenshot 01 captured");

    // 2. Click different nodes -> inspector switches
    const unselectedCandId = await evalJs("document.querySelector('#nodes-layer .node[data-type=\"QuestionCandidate\"].branch-dim').getAttribute('data-node-id')");
    await clickNode(unselectedCandId);
    await waitFor("document.getElementById('inspector-body').innerText.includes('探索角度')");
    check("candidate inspector shows angle and status", await evalJs("document.getElementById('inspector-body').innerText.includes('PROPOSED')"));
    const answerId = await evalJs("document.querySelector('#nodes-layer .node[data-type=\"Answer\"]').getAttribute('data-node-id')");
    await clickNode(answerId);
    await waitFor("document.getElementById('inspector-body').innerText.includes('内容可见性')");
    const answerInspector = await evalJs("document.getElementById('inspector-body').innerText");
    check("answer inspector does not expose raw text", !answerInspector.includes("我主要管理读书笔记"));
    const infoId = await evalJs("document.querySelector('#nodes-layer .node[data-type=\"InfoNode\"]').getAttribute('data-node-id')");
    await clickNode(infoId);
    await waitFor("document.getElementById('inspector-body').innerText.includes('类型 / 激活')");
    check("infonode inspector shows source/version/activation", await evalJs("document.getElementById('inspector-body').innerText.includes('来源') && document.getElementById('inspector-body').innerText.includes('版本')"));
    await shot("02-graph-node-inspector-infonode.png");
    ok("screenshot 02 captured");
    const analysisId = await evalJs("document.querySelector('#nodes-layer .node[data-type=\"Analysis\"]').getAttribute('data-node-id')");
    await clickNode(analysisId);
    await waitFor("document.getElementById('inspector-body').innerText.includes('反馈摘要')");
    check("analysis inspector lists produced nodes", await evalJs("document.getElementById('inspector-body').innerText.includes('InfoNode')"));

    // 3. Collapse / expand branch
    const csetId = await evalJs("document.querySelector('#nodes-layer .node[data-type=\"CandidateSet\"] .node-toggle') ? document.querySelector('#nodes-layer .node[data-type=\"CandidateSet\"] .node-toggle').parentElement.getAttribute('data-node-id') : ''");
    check("candidate set has branch toggle", !!csetId);
    const countBefore = await evalJs("document.querySelectorAll('#nodes-layer .node').length");
    await clickToggle(csetId);
    await waitFor(`document.querySelectorAll('#nodes-layer .node').length < ${countBefore}`);
    const countCollapsed = await evalJs("document.querySelectorAll('#nodes-layer .node').length");
    check("collapse hides descendants", countCollapsed < countBefore, `${countBefore} -> ${countCollapsed}`);
    await clickToggle(csetId);
    await waitFor(`document.querySelectorAll('#nodes-layer .node').length === ${countBefore}`);
    ok("expand restores branch nodes", "count=" + countBefore);

    // 4. Zoom + pan + Fit to View
    const rect = await evalJs("(() => { const r = document.getElementById('graph-svg').getBoundingClientRect(); return {x:r.left,y:r.top,w:r.width,h:r.height}; })()");
    const beforeZoom = await evalJs("document.getElementById('world').getAttribute('transform')");
    await send("Input.dispatchMouseEvent", { type: "mouseWheel", x: rect.x + rect.w * 0.5, y: rect.y + rect.h * 0.5, deltaX: 0, deltaY: -240 });
    await sleep(250);
    const afterZoom = await evalJs("document.getElementById('world').getAttribute('transform')");
    check("wheel zoom changes transform", beforeZoom !== afterZoom);
    const dragX = rect.x + 28, dragY = rect.y + rect.h - 90;
    await send("Input.dispatchMouseEvent", { type: "mousePressed", x: dragX, y: dragY, button: "left", clickCount: 1 });
    await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: dragX + 46, y: dragY - 24, button: "left" });
    await send("Input.dispatchMouseEvent", { type: "mouseReleased", x: dragX + 46, y: dragY - 24, button: "left", clickCount: 1 });
    await sleep(250);
    const afterPan = await evalJs("document.getElementById('world').getAttribute('transform')");
    check("canvas pan changes transform", afterPan !== afterZoom);
    await evalJs("document.getElementById('btn-fit').click()");
    await sleep(250);
    const zoomLabel = await evalJs("document.getElementById('zoom-label').textContent");
    check("fit to view updates zoom label", /%$/.test(zoomLabel), zoomLabel);

    // 5. Task switch
    await evalJs(`(() => {
      const items = [...document.querySelectorAll('#task-tree .task-item')];
      const target = items.find(el => el.innerText.includes('梳理知识库的标签与分类体系'));
      if (!target) throw new Error('task2 nav missing');
      target.click(); return true;
    })()`);
    await waitFor("document.getElementById('task-title').textContent.includes('梳理知识库的标签与分类体系')");
    await waitFor("document.querySelectorAll('#nodes-layer .node').length === 5");
    check("task switch loads candidate-only graph", (await nodeTypes()).QuestionCandidate === 3);
    const rows = await evalJs("document.querySelectorAll('#action-body .cand-row').length");
    check("candidate action panel lists branches", rows === 3);
    await shot("03-graph-candidate-selection.png");
    ok("screenshot 03 captured");

    // 6. Select candidate through Panel UI, verify graph updates and survives reload
    await evalJs(`(() => {
      const cbs = [...document.querySelectorAll('#action-body .cand-row input[type=checkbox]')];
      cbs[1].checked = true;
      cbs[1].dispatchEvent(new Event('change', {bubbles:true}));
      const btn = [...document.querySelectorAll('#action-body button')].find(b => b.textContent.includes('选择并开始'));
      if (!btn) throw new Error('select button missing');
      btn.click(); return true;
    })()`);
    await waitFor("document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"]').length === 1");
    await waitFor("document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"].is-current').length === 1");
    const afterSelectTypes = await nodeTypes();
    check("UI selection creates Question node", afterSelectTypes.Question === 1);
    check("UI selection keeps all 3 candidate branches", afterSelectTypes.QuestionCandidate === 3);
    const selectedInspector = await evalJs("document.getElementById('inspector-body').innerText");
    check("new current question selected in inspector", selectedInspector.includes("为什么问"));
    const pathEdgesAfter = await evalJs("document.querySelectorAll('#edges-layer .edge.on-path').length");
    check("selected path highlighted after UI selection", pathEdgesAfter >= 2, "onPathEdges=" + pathEdgesAfter);
    await shot("04-graph-after-ui-selection.png");
    ok("screenshot 04 captured");

    // Refresh page: graph must come from persisted state (hash keeps task)
    await send("Page.reload", { ignoreCache: true });
    await waitFor("document.readyState === 'complete'");
    await waitFor("document.getElementById('workbench') && !document.getElementById('workbench').hidden");
    await waitFor("document.getElementById('task-title').textContent.includes('梳理知识库的标签与分类体系')");
    await waitFor("document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"]').length === 1");
    check("page reload keeps persisted question", await evalJs("document.querySelectorAll('#nodes-layer .node[data-type=\"Question\"].is-current').length === 1"));
    check("page reload keeps candidate branches", (await nodeTypes()).QuestionCandidate === 3);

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
