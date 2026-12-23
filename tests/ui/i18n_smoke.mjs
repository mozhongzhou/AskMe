#!/usr/bin/env node
// Real-browser i18n smoke test using local Edge headless via CDP (no npm dependencies).
//
// Usage:
//   node tests/ui/i18n_smoke.mjs --url http://127.0.0.1:18741/ \
//     --sentinels "关闭,事实,下一步,继续,其他,学习教练"
//
// The page must already be backed by a running AskMe daemon with a task whose user
// content contains all sentinel words (see run_i18n_smoke.py).
"use strict";
import { spawn } from "child_process";
import fs from "fs";
import os from "os";
import path from "path";

function arg(name) {
  const i = process.argv.indexOf(name);
  return i >= 0 ? process.argv[i + 1] : null;
}
const BASE = (arg("--url") || "http://127.0.0.1:18741/").replace(/\/+$/, "");
const SENTINELS = (arg("--sentinels") || "关闭,事实,下一步,继续,其他,学习教练").split(",").map(s => s.trim()).filter(Boolean);
const EDGE_CANDIDATES = [
  process.env.EDGE_PATH,
  "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
  "/usr/bin/microsoft-edge",
  "/usr/bin/microsoft-edge-stable",
  "/usr/bin/google-chrome",
  "/usr/bin/chromium",
].filter(Boolean);
const EDGE = EDGE_CANDIDATES.find(p => fs.existsSync(p));
if (!EDGE) {
  console.error("SKIP/FAIL: no Chromium/Edge binary found; set EDGE_PATH to run the UI smoke");
  process.exit(2);
}
const PROFILE = path.join(os.tmpdir(), "askme-i18n-smoke-" + process.pid);
fs.rmSync(PROFILE, { recursive: true, force: true });
fs.mkdirSync(PROFILE, { recursive: true });
const DEBUG_PORT = 19450 + (process.pid % 150);

const sleep = (ms) => new Promise(r => setTimeout(r, ms));
const results = [];
function check(name, cond, detail = "") {
  results.push({ name, ok: !!cond, detail });
  if (!cond) throw new Error("FAILED: " + name + (detail ? " · " + detail : ""));
  console.log("ok -", name, detail ? "(" + detail + ")" : "");
}

const browser = spawn(EDGE, [
  "--headless=new", `--remote-debugging-port=${DEBUG_PORT}`, `--user-data-dir=${PROFILE}`,
  "--no-first-run", "--no-default-browser-check", "--disable-gpu", "--hide-scrollbars",
  "--window-size=1440,1000", "about:blank",
], { stdio: "ignore" });

let ws;
let send;
let evalJs;
let waitFor;

async function openPage(url) {
  await send("Page.navigate", { url });
  await waitFor("document.readyState === 'complete'", 20000);
}

async function waitAppReady(lang) {
  await waitFor(`!!(window.AskMeI18n && window.AskMeI18n.lang === ${JSON.stringify(lang)})`, 20000);
  await waitFor("!document.getElementById('app').hidden", 20000);
  await waitFor("document.querySelectorAll('#nodes-layer .gnode').length >= 1", 20000);
}

async function openFocus() {
  const opened = await evalJs(`(() => {
    const el = document.querySelector('#nodes-layer .gnode[data-kind="question"]');
    if (!el) return false;
    el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
    return true;
  })()`);
  check("active question node exists", opened);
  await waitFor("!document.getElementById('focus-backdrop').hidden", 10000);
}

(async () => {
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
      if (msg.method === "Runtime.exceptionThrown") {
        console.error("PAGE EXCEPTION:", JSON.stringify(msg.params.exceptionDetails).slice(0, 1200));
      }
      if (msg.id && pending.has(msg.id)) {
        const { resolve, reject } = pending.get(msg.id); pending.delete(msg.id);
        if (msg.error) reject(new Error(JSON.stringify(msg.error))); else resolve(msg.result);
      }
    };
    send = (method, params = {}) => new Promise((resolve, reject) => {
      const id = nextId++; pending.set(id, { resolve, reject });
      ws.send(JSON.stringify({ id, method, params }));
    });
    evalJs = async (expression) => {
      const r = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
      if (r.exceptionDetails) throw new Error("JS exception: " + JSON.stringify(r.exceptionDetails));
      return r.result.value;
    };
    waitFor = async (expr, timeout = 15000) => {
      const t0 = Date.now();
      while (Date.now() - t0 < timeout) {
        try { if (await evalJs(expr)) return; } catch (e) { /* retry */ }
        await sleep(100);
      }
      throw new Error("waitFor timeout: " + expr);
    };

    await send("Page.enable");
    await send("Runtime.enable");
    await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false });

    // 1. English via ?lang=en
    await openPage(BASE + "/?lang=en");
    await waitAppReady("en");
    const enBody = await evalJs("document.body.innerText");
    for (const s of SENTINELS) check(`en page preserves user sentinel: ${s}`, enBody.includes(s));
    check("en UI label Generate execution handoff package", enBody.includes("Generate execution handoff package"));
    check("en UI label Learning path", enBody.includes("Learning path"));
    check("en UI label New", enBody.includes("New"));
    check("en page has no Chinese UI label 生成执行交接包", !enBody.includes("生成执行交接包"));
    check("en page has no Chinese UI label 学习路径", !enBody.includes("学习路径"));
    const toggleEn = await evalJs("(() => { const b = document.getElementById('btn-lang-toggle'); return b ? {text: b.textContent, title: b.title} : null; })()");
    check("language toggle present on English page", toggleEn && toggleEn.text.trim() === "中文", JSON.stringify(toggleEn));
    check("html lang is en", (await evalJs("document.documentElement.lang")) === "en");

    // 1b. Side panel collapse/expand (regression: state used to update only localStorage)
    const panelState = () => evalJs(`(() => {
      const layout = document.getElementById('task-layout');
      const side = document.querySelector('aside.task-side');
      const shelf = document.querySelector('aside.info-shelf');
      const lt = document.getElementById('btn-toggle-left');
      const rt = document.getElementById('btn-toggle-right');
      const hidden = (el) => !el || getComputedStyle(el).display === 'none' || el.getBoundingClientRect().width === 0;
      return {
        leftClass: layout.classList.contains('left-collapsed'),
        rightClass: layout.classList.contains('right-collapsed'),
        sideHidden: hidden(side), shelfHidden: hidden(shelf),
        ltActive: lt.classList.contains('active'), ltAria: lt.getAttribute('aria-expanded'), ltTitle: lt.title,
        rtActive: rt.classList.contains('active'), rtAria: rt.getAttribute('aria-expanded'), rtTitle: rt.title,
        lsLeft: localStorage.getItem('askme.leftCollapsed'),
        lsRight: localStorage.getItem('askme.rightCollapsed'),
      };
    })()`);
    const clickId = async (id) => {
      await evalJs(`document.getElementById(${JSON.stringify(id)}).click()`);
      await sleep(250);
    };
    const p0 = await panelState();
    check("panels start expanded", !p0.leftClass && !p0.rightClass && !p0.sideHidden && !p0.shelfHidden, JSON.stringify(p0));
    check("left toggle starts expanded", p0.ltActive && p0.ltAria === "true" && p0.ltTitle === "Collapse left task panel", JSON.stringify([p0.ltActive, p0.ltAria, p0.ltTitle]));
    check("right toggle starts expanded", p0.rtActive && p0.rtAria === "true" && p0.rtTitle === "Collapse right info panel", JSON.stringify([p0.rtActive, p0.rtAria, p0.rtTitle]));

    await clickId("btn-toggle-left");
    const p1 = await panelState();
    check("topbar left toggle collapses immediately", p1.leftClass && p1.sideHidden, JSON.stringify([p1.leftClass, p1.sideHidden, p1.sideHidden ? "hidden" : "visible"]));
    check("left toggle reflects collapsed state", !p1.ltActive && p1.ltAria === "false" && p1.ltTitle === "Expand left task panel", JSON.stringify([p1.ltActive, p1.ltAria, p1.ltTitle]));
    check("left collapse persists to localStorage", p1.lsLeft === "1", String(p1.lsLeft));
    await clickId("btn-toggle-left");
    const p2 = await panelState();
    check("topbar left toggle expands again", !p2.leftClass && !p2.sideHidden && p2.ltActive && p2.ltAria === "true" && p2.ltTitle === "Collapse left task panel", JSON.stringify(p2));

    await clickId("btn-collapse-left");
    const p3 = await panelState();
    check("sidebar left collapse button collapses immediately", p3.leftClass && p3.sideHidden && !p3.ltActive && p3.ltAria === "false", JSON.stringify(p3));
    await clickId("btn-toggle-left");
    const p4 = await panelState();
    check("left expands again after sidebar collapse", !p4.leftClass && !p4.sideHidden && p4.ltActive && p4.ltAria === "true", JSON.stringify(p4));

    await clickId("btn-toggle-right");
    const p5 = await panelState();
    check("topbar right toggle collapses immediately", p5.rightClass && p5.shelfHidden, JSON.stringify([p5.rightClass, p5.shelfHidden]));
    check("right toggle reflects collapsed state", !p5.rtActive && p5.rtAria === "false" && p5.rtTitle === "Expand right info panel", JSON.stringify([p5.rtActive, p5.rtAria, p5.rtTitle]));
    check("right collapse persists to localStorage", p5.lsRight === "1", String(p5.lsRight));
    await clickId("btn-toggle-right");
    const p6 = await panelState();
    check("topbar right toggle expands again", !p6.rightClass && !p6.shelfHidden && p6.rtActive && p6.rtAria === "true" && p6.rtTitle === "Collapse right info panel", JSON.stringify(p6));

    await clickId("btn-collapse-right");
    const p7 = await panelState();
    check("sidebar right collapse button collapses immediately", p7.rightClass && p7.shelfHidden && !p7.rtActive && p7.rtAria === "false", JSON.stringify(p7));
    await clickId("btn-toggle-right");
    const p8 = await panelState();
    check("right expands again after sidebar collapse", !p8.rightClass && !p8.shelfHidden && p8.rtActive && p8.rtAria === "true", JSON.stringify(p8));

    // 1c. Workspace folder collapse/expand in the left sidebar
    const wsFolderState = () => evalJs(`(() => {
      const group = Array.from(document.querySelectorAll('.ws-group')).find(g => g.querySelector('.task-item')) || document.querySelector('.ws-group');
      if (!group) return null;
      const btn = group.querySelector('button.ws-folder');
      const children = group.querySelector('.ws-children');
      const item = children.querySelector('.task-item');
      return {
        ariaExpanded: btn.getAttribute('aria-expanded'),
        chev: (btn.querySelector('.ws-chev') || {}).textContent || '',
        hidden: children.hidden,
        visible: !!(item && item.getBoundingClientRect().width > 0),
      };
    })()`);
    const clickWsFolder = async () => {
      await evalJs(`(() => {
        const group = Array.from(document.querySelectorAll('.ws-group')).find(g => g.querySelector('.task-item')) || document.querySelector('.ws-group');
        const btn = group && group.querySelector('button.ws-folder');
        if (btn) btn.click();
        return !!btn;
      })()`);
      await sleep(150);
    };
    const w0 = await wsFolderState();
    check("workspace folder starts expanded", w0 && w0.ariaExpanded === "true" && !w0.hidden && w0.visible, JSON.stringify(w0));
    await clickWsFolder();
    const w1 = await wsFolderState();
    check("workspace folder collapses on click", w1 && w1.ariaExpanded === "false" && w1.hidden && w1.chev === "▸" && !w1.visible, JSON.stringify(w1));
    await clickWsFolder();
    const w2 = await wsFolderState();
    check("workspace folder expands on click again", w2 && w2.ariaExpanded === "true" && !w2.hidden && w2.visible, JSON.stringify(w2));

    // 2. Focus modal + draft in English
    await openFocus();
    const enFocusTitle = await evalJs("document.getElementById('focus-title').innerText");
    check("en focus title preserves user sentinel", SENTINELS.some(s => enFocusTitle.includes(s)), enFocusTitle.slice(0, 60));
    const enSubmit = await evalJs("document.querySelector('#focus-backdrop button[data-action=\"submit\"]').textContent.trim()");
    check("en focus submit label", enSubmit === "Submit answer", enSubmit);
    const enPlaceholder = await evalJs("document.getElementById('focus-answer').getAttribute('placeholder')");
    check("en focus placeholder translated", enPlaceholder.startsWith("Type your answer"), enPlaceholder);
    const draftText = "草稿保留：" + SENTINELS.join(" / ");
    await evalJs(`(() => {
      const ta = document.getElementById('focus-answer');
      ta.value = ${JSON.stringify(draftText)};
      ta.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    })()`);
    await sleep(150);

    // 3. Language switch via top-bar toggle (reloads without ?lang)
    await evalJs("document.getElementById('btn-lang-toggle').click()");
    await sleep(400);
    await waitAppReady("zh-CN");
    const zhBody = await evalJs("document.body.innerText");
    for (const s of SENTINELS) check(`zh page preserves user sentinel: ${s}`, zhBody.includes(s));
    check("zh UI label 生成执行交接包", zhBody.includes("生成执行交接包"));
    check("zh UI label 学习路径", zhBody.includes("学习路径"));
    check("zh UI label 新建", zhBody.includes("新建"));
    check("zh page has no English UI label Generate execution handoff package", !zhBody.includes("Generate execution handoff package"));
    check("html lang is zh-CN", (await evalJs("document.documentElement.lang")) === "zh-CN");
    const toggleZh = await evalJs("document.getElementById('btn-lang-toggle').textContent.trim()");
    check("language toggle shows EN on Chinese page", toggleZh === "EN", toggleZh);

    // 4. Reopen focus after language switch: draft + content preserved, UI in Chinese
    await openFocus();
    const zhFocusTitle = await evalJs("document.getElementById('focus-title').innerText");
    check("zh focus title preserves user sentinel", SENTINELS.some(s => zhFocusTitle.includes(s)), zhFocusTitle.slice(0, 60));
    const zhSubmit = await evalJs("document.querySelector('#focus-backdrop button[data-action=\"submit\"]').textContent.trim()");
    check("zh focus submit label", zhSubmit === "提交回答", zhSubmit);
    const zhPlaceholder = await evalJs("document.getElementById('focus-answer').getAttribute('placeholder')");
    check("zh focus placeholder translated", zhPlaceholder.includes("草稿"), zhPlaceholder);
    const draftAfter = await evalJs("document.getElementById('focus-answer').value");
    check("draft survives language switch with user content intact", draftAfter === draftText, draftAfter.slice(0, 40));

    // 5. Unknown locale falls back to English even with stored zh preference
    await openPage(BASE + "/?lang=fr");
    await waitAppReady("en");
    check("unknown ?lang=fr normalizes to en", (await evalJs("window.AskMeI18n.lang")) === "en");
    check("unknown locale page shows English label", (await evalJs("document.body.innerText")).includes("Generate execution handoff package"));

    console.log(`i18n UI smoke OK (${results.length} checks)`);
    process.exitCode = 0;
  } catch (err) {
    console.error(err && err.stack ? err.stack : String(err));
    try {
      const debug = await evalJs("JSON.stringify({href: location.href, lang: window.AskMeI18n && window.AskMeI18n.lang, title: document.title, appHidden: document.getElementById('app') && document.getElementById('app').hidden, welcomeHidden: document.getElementById('welcome-view') && document.getElementById('welcome-view').hidden, body: (document.body.innerText || '').slice(0, 800)})");
      console.error("DEBUG STATE:", debug);
    } catch (e) { console.error("DEBUG FAILED", e); }
    process.exitCode = 1;
  } finally {
    try { if (ws) ws.close(); } catch (e) { /* ignore */ }
    try { browser.kill(); } catch (e) { /* ignore */ }
    await sleep(300);
    fs.rmSync(PROFILE, { recursive: true, force: true });
  }
})().catch(err => { console.error(err); process.exit(1); });