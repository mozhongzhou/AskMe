/* AskMe Workbench — KaTeX math rendering module */
(() => {
  "use strict";
  window.AskMeMath = {
    attach() {
  const HAS_MATH_RE = /\$/;

  function normalizeMathExpr(expr) {
    let out = String(expr || "");
    // Force limits above/below for limit-like operators.
    out = out.replace(/\\(lim|sum|prod|max|min|sup|inf)(?![A-Za-z])(?!\s*\\limits)(?=\s*[_^])/g, "\\$1\\limits");
    // Integrals use side limits; strip any \limits after integral operators.
    out = out.replace(/\\(int|iint|iiint|oint)\s*\\limits(?![A-Za-z])/g, "\\$1");
    return out;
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
      // Inline $...$ must not start with whitespace/end-of-text/newline.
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
      // No trailing space inside; closing $ followed by a digit is currency-like.
      if (!expr.trim() || /\s$/.test(expr) || /\d/.test(nextCh)) { i += 1; continue; }
      spans.push({ start: i, end: close + 1, display: false, expr });
      i = close + 1;
    }
    return spans;
  }

  function plainMathText(raw) {
    // Show Markdown-escaped literal brackets/dollars as plain characters outside math
    // (local convention: year labels are written as escaped bracketed blocks like [year-question-sequence-points]).
    return String(raw).replace(/\\([$\[\]()])/g, "$1");
  }

  function renderMathText(el, text) {
    if (!el) return;
    const raw = String(text == null ? "" : text);
    if (!raw) { el.textContent = ""; return; }
    if (!window.katex || !HAS_MATH_RE.test(raw)) {
      el.textContent = plainMathText(raw);
      return;
    }
    const spans = findMathSpans(raw);
    if (!spans.length) { el.textContent = plainMathText(raw); return; }
    const frag = document.createDocumentFragment();
    let last = 0;
    for (const span of spans) {
      if (span.start > last) frag.appendChild(document.createTextNode(plainMathText(raw.slice(last, span.start))));
      try {
        const box = document.createElement(span.display ? "div" : "span");
        box.className = span.display ? "math-display" : "math-inline";
        const expr = normalizeMathExpr(span.expr.trim());
        box.innerHTML = window.katex.renderToString(expr, {
          displayMode: span.display, throwOnError: true, strict: "ignore",
        });
        frag.appendChild(box);
      } catch (_) {
        // Invalid KaTeX: keep the original delimiters/text instead of showing a red error.
        frag.appendChild(document.createTextNode(raw.slice(span.start, span.end)));
      }
      last = span.end;
    }
    if (last < raw.length) frag.appendChild(document.createTextNode(plainMathText(raw.slice(last))));
    el.replaceChildren(frag);
  }

  function measureMathHeight(text, width, font) {
    let host = document.getElementById("math-measure-host");
    if (!host) {
      host = document.createElement("div");
      host.id = "math-measure-host";
      host.className = "math-measure-host";
      document.body.appendChild(host);
    }
    const probe = document.createElement("div");
    probe.className = "node-math-measure qtitle";
    probe.style.width = `${Math.max(40, width)}px`;
    probe.style.fontSize = `${font}px`;
    host.appendChild(probe);
    renderMathText(probe, text);
    const h = Math.max(probe.scrollHeight || 0, probe.getBoundingClientRect().height || 0);
    probe.remove();
    return Math.max(h, font * 1.46);
  }


      return { HAS_MATH_RE, normalizeMathExpr, findMathSpans, plainMathText, renderMathText, measureMathHeight };
    }
  };
})();
