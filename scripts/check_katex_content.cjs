#!/usr/bin/env node
// Real-KaTeX validation gate for AskMe stored content (answers, info nodes, results, etc.).
// Mirrors the panel renderer's delimiters: only $...$ and $$...$$ are math spans.
// Usage: node scripts/check_katex_content.cjs <texts.json> [katex-module-path]
const fs = require("fs");
const path = require("path");

function loadKatex(explicit) {
  const candidates = [
    explicit,
    process.env.KATEX_MODULE,
    path.join(__dirname, "..", "src", "askme", "web", "vendor", "katex", "katex.min.js"),
    path.join(__dirname, "..", "node_modules", "katex"),
    path.join(process.env.HERMES_HOME || "", "hermes-agent", "node_modules", ".pnpm", "katex@0.19.0", "node_modules", "katex"),
    path.join(process.env.LOCALAPPDATA || "", "hermes", "hermes-agent", "node_modules", ".pnpm", "katex@0.19.0", "node_modules", "katex"),
  ].filter(Boolean);
  for (const c of candidates) {
    try { return require(c); } catch (_) { /* try next */ }
  }
  console.error("Cannot load katex. Set KATEX_MODULE or pass the module path as argv[3].");
  process.exit(2);
}

function findMathSpans(raw) {
  const spans = [];
  let i = 0;
  const n = raw.length;
  while (i < n) {
    const ch = raw[i];
    if (ch === "\\" && raw[i + 1] === "$") { i += 2; continue; }
    if (ch !== "$") { i += 1; continue; }
    if (raw[i + 1] === "$") {
      const close = raw.indexOf("$$", i + 2);
      if (close < 0) { i += 2; continue; }
      const expr = raw.slice(i + 2, close);
      if (expr.trim()) spans.push({ start: i, end: close + 2, display: true, expr });
      i = close + 2;
      continue;
    }
    if (i + 1 >= n || /\s/.test(raw[i + 1])) { i += 1; continue; }
    let j = i + 1;
    let close = -1;
    while (j < n) {
      if (raw[j] === "\\" && raw[j + 1] === "$") { j += 2; continue; }
      if (raw[j] === "\n") break;
      if (raw[j] === "$") { close = j; break; }
      j += 1;
    }
    if (close < 0) { i += 1; continue; }
    const expr = raw.slice(i + 1, close);
    const nextCh = raw[close + 1] || "";
    if (!expr.trim() || /\s$/.test(expr) || /\d/.test(nextCh)) { i += 1; continue; }
    spans.push({ start: i, end: close + 1, display: false, expr });
    i = close + 1;
  }
  return spans;
}

const input = process.argv[2];
if (!input) { console.error("Usage: node check_katex_content.cjs <texts.json> [katex-module-path]"); process.exit(2); }
const katex = loadKatex(process.argv[3]);
const items = JSON.parse(fs.readFileSync(input, "utf8"));
let total = 0;
const report = [];
for (const item of items) {
  for (const span of findMathSpans(String(item.text || ""))) {
    total += 1;
    try {
      katex.renderToString(span.expr.trim(), { throwOnError: true, strict: true, displayMode: span.display });
    } catch (e) {
      report.push({ source: item.source || item.table || "?", formula: span.expr.trim().slice(0, 100), msg: String(e.message || e).split("\n")[0].slice(0, 160) });
    }
  }
}
console.log(`formulas: ${total}, failures: ${report.length}`);
for (const r of report.slice(0, 50)) console.log(`  BAD ${r.source} ${r.formula} — ${r.msg}`);
process.exit(report.length ? 1 : 0);
