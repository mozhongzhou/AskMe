/* AskMe Workbench — graph geometry/layout/measuring module */
(() => {
  "use strict";
  // Module-local constants (were previously in workbench.js's IIFE closure; must
  // stay inside this module now that it is loaded as a separate file).
  const SVG_NS = "http://www.w3.org/2000/svg";
  const NODE_GAP = 28;
  function translate(key, params, fallback) {
    const I18n = window.AskMeI18n;
    return I18n && typeof I18n.t === "function" ? I18n.t(key, params, fallback) : (fallback !== undefined ? fallback : key);
  }

  window.AskMeGraphCore = {
    attach(ctx) {
      const { escapeText, HAS_MATH_RE, measureMathHeight, renderMathText } = ctx;
  const INFO_STYLES = {
    FACT_CLAIM:      { fill: "#142235", stroke: "#4777b8", tag: "#9cc4ff", bar: "#6ea8fe", labelKey: "info.kind.FACT_CLAIM" },
    PREFERENCE:      { fill: "#241c33", stroke: "#7356a8", tag: "#c9b4ff", bar: "#b79cff", labelKey: "info.kind.PREFERENCE" },
    CONSTRAINT:      { fill: "#2a2418", stroke: "#a88439", tag: "#f4d18a", bar: "#f4c76b", labelKey: "info.kind.CONSTRAINT" },
    BELIEF:          { fill: "#30202a", stroke: "#a45b86", tag: "#f2b5d3", bar: "#e68ab8", labelKey: "info.kind.BELIEF" },
    VALUE:           { fill: "#1c2a2c", stroke: "#4b8c93", tag: "#9de0e0", bar: "#5fc7cf", labelKey: "info.kind.VALUE" },
    CAPABILITY:      { fill: "#1c2831", stroke: "#4f87aa", tag: "#a9dcff", bar: "#68b8e8", labelKey: "info.kind.CAPABILITY" },
    ASSUMPTION:      { fill: "#2b2219", stroke: "#9a7440", tag: "#f0c898", bar: "#e6a25f", labelKey: "info.kind.ASSUMPTION" },
    PREDICTION:      { fill: "#232233", stroke: "#6760a8", tag: "#c4bfff", bar: "#8f87e8", labelKey: "info.kind.PREDICTION" },
    UNKNOWN:         { fill: "#222831", stroke: "#8f7bd8", tag: "#d7ccff", bar: "#a48df0", labelKey: "info.kind.UNKNOWN" },
    IDENTITY_STABLE: { fill: "#1d2a35", stroke: "#4c7f9e", tag: "#a9d7ef", bar: "#66b0d6", labelKey: "info.kind.IDENTITY_STABLE" },
    DERIVED_SUMMARY: { fill: "#1e2f29", stroke: "#4d8c76", tag: "#a9dfcc", bar: "#6cc2a5", labelKey: "info.kind.DERIVED_SUMMARY" },
  };

  function infoStyle(kind) {
    return INFO_STYLES[kind] || { fill: "#1d2733", stroke: "#536577", tag: "#b6c5d8", bar: "#8ea4bf", labelKey: null };
  }

  function svgEl(tag, attrs = {}) {
    const el = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
    return el;
  }

  function textUnits(ch) {
    const code = ch.codePointAt(0) || 0;
    return code > 255 ? 2 : 1;
  }

  function wrapByUnits(text, maxUnits, maxLines) {
    const clean = escapeText(text);
    if (!clean) return [translate("common.noContent", null, "(no content)")];
    const charset = Array.from(clean);
    const lines = [];
    let line = "";
    let units = 0;
    for (const ch of charset) {
      const u = textUnits(ch);
      if (units + u > maxUnits && line) {
        lines.push(line.trimEnd());
        line = "";
        units = 0;
        if (lines.length >= maxLines) break;
      }
      line += ch;
      units += u;
    }
    if (lines.length < maxLines && line.trim()) lines.push(line.trimEnd());
    if (!lines.length) lines.push(clean.slice(0, maxUnits));
    // ellipsis if there is remaining text and we consumed all lines
    const consumed = lines.join("").replace(/\s+/g, "").length;
    const total = clean.replace(/\s+/g, "").length;
    if (consumed < total && lines.length) {
      const last = lines[lines.length - 1];
      lines[lines.length - 1] = last.length > 1 ? last.slice(0, -1) + "…" : last + "…";
    }
    return lines;
  }

  function thinkElapsedSeconds(sinceIso) {
    const t = Date.parse(sinceIso || "");
    if (!Number.isFinite(t)) return null;
    return Math.max(0, Math.floor((Date.now() - t) / 1000));
  }

  function formatDuration(sec) {
    const I18n = window.AskMeI18n;
    if (I18n && typeof I18n.formatDuration === "function") return I18n.formatDuration(sec);
    return sec == null ? "" : `${sec}s`;
  }

  function updateThinkElapsed() {
    document.querySelectorAll("#nodes-layer .think-elapsed").forEach(el => {
      const sec = thinkElapsedSeconds(el.dataset.since);
      if (sec == null) return;
      const label = el.dataset.labelKey ? translate(el.dataset.labelKey) : (el.dataset.label || "");
      const detail = el.dataset.detailKey ? translate(el.dataset.detailKey) : (el.dataset.detail || "");
      el.textContent = translate("think.elapsedLine", { label, duration: formatDuration(sec), detail });
    });
  }
  window.setInterval(updateThinkElapsed, 500);

  function measureNode(n) {
    const clean = escapeText(n.label) || translate("common.noContent", null, "(no content)");
    const totalUnits = Array.from(clean).reduce((a, ch) => a + textUnits(ch), 0);
    let cfg;
    if (n.type === "TaskRoot") {
      cfg = { minFont: 14, maxFont: 24, fScale: 100, pad: 24, minW: 250, maxW: 780,
              wScale: 120, maxLines: 4, topPad: 18, bottomPad: 16, sub: true };
    } else if (n.type === "Question") {
      cfg = { minFont: 12, maxFont: 22, fScale: 90, pad: 20, minW: 190, maxW: 700,
              wScale: 110, maxLines: 5, topPad: 15, bottomPad: 14, sub: true };
    } else if (n.type === "Think") {
      cfg = { minFont: 12.5, maxFont: 18, fScale: 80, pad: 18, minW: 270, maxW: 470,
              wScale: 105, maxLines: 3, topPad: 14, bottomPad: 14, sub: true };
    } else {
      cfg = { minFont: 9.5, maxFont: 21.5, fScale: 90, pad: 18, minW: 130, maxW: 640,
              wScale: 110, maxLines: 6, topPad: 13, bottomPad: 14, sub: false };
    }
    const grow = 1 - Math.exp(-totalUnits / cfg.wScale);
    const growFont = 1 - Math.exp(-totalUnits / cfg.fScale);
    const font = Math.round((cfg.minFont + (cfg.maxFont - cfg.minFont) * growFont) * 10) / 10;
    const w = Math.round(cfg.minW + (cfg.maxW - cfg.minW) * grow);
    const maxUnits = Math.max(8, Math.floor((w - cfg.pad * 2) / (font * 0.52)));
    const lines = wrapByUnits(clean, maxUnits, cfg.maxLines);
    const lineH = Math.round(font * 1.46);
    const tagFont = Math.max(9, Math.round(font * 0.68 * 10) / 10);
    const subFont = Math.max(9, Math.round(font * 0.64 * 10) / 10);
    const tagBase = cfg.topPad + tagFont;
    const titleBase = tagBase + 11 + font;
    if (HAS_MATH_RE.test(clean) && window.katex) {
      const mathTop = titleBase - font * 0.92;
      const mathWidth = Math.max(40, w - cfg.pad * 2);
      const mathHeight = measureMathHeight(clean, mathWidth, font);
      if (cfg.sub) {
        const subBase = Math.round(mathTop + mathHeight + font * 0.18 + 9 + subFont);
        const h = Math.round(subBase + subFont * 0.25 + cfg.bottomPad);
        return { w, h, lines, font, lineH, pad: cfg.pad, tagFont, subFont,
                 tagBase, titleBase, subBase, math: true, mathTop, mathHeight };
      }
      const h = Math.round(mathTop + mathHeight + cfg.bottomPad + 2);
      return { w, h, lines, font, lineH, pad: cfg.pad, tagFont, subFont,
               tagBase, titleBase, math: true, mathTop, mathHeight };
    }
    const lastBase = titleBase + (lines.length - 1) * lineH;
    if (cfg.sub) {
      const subBase = lastBase + font * 0.25 + 9 + subFont;
      const h = Math.round(subBase + subFont * 0.25 + cfg.bottomPad);
      return { w, h, lines, font, lineH, pad: cfg.pad, tagFont, subFont,
               tagBase, titleBase, subBase };
    }
    const h = Math.round(lastBase + font * 0.3 + cfg.bottomPad + 4);
    return { w, h, lines, font, lineH, pad: cfg.pad, tagFont, subFont,
             tagBase, titleBase };
  }

  function addTextBlock(parent, lines, x, y, cls, lineHeight = 16, style = null, fontSize = null) {
    lines.forEach((line, idx) => {
      const t = svgEl("text", { x, y: y + idx * lineHeight, class: cls });
      if (style) t.style.fill = style;
      if (fontSize) t.style.fontSize = `${fontSize}px`;
      t.textContent = line;
      parent.appendChild(t);
    });
  }

  function addNodeTitle(parent, label, sz, x, y0, cls) {
    if (sz.math && sz.mathHeight) {
      const width = Math.max(40, sz.w - 2 * sz.pad);
      const fo = svgEl("foreignObject", {
        x, y: y0 + sz.mathTop, width, height: sz.mathHeight + 6, class: "node-math-fo",
      });
      const div = document.createElementNS("http://www.w3.org/1999/xhtml", "div");
      div.setAttribute("class", "node-math " + cls);
      div.style.width = `${width}px`;
      div.style.height = `${sz.mathHeight + 6}px`;
      renderMathText(div, label || "");
      fo.appendChild(div);
      parent.appendChild(fo);
      return;
    }
    addTextBlock(parent, sz.lines, x, y0 + sz.titleBase, cls, sz.lineH, null, sz.font);
  }

  function relaxCollisions(positions, sizes, fixedIds = new Set()) {
    const ids = Array.from(positions.keys());
    for (let iter = 0; iter < 180; iter += 1) {
      let moved = false;
      for (let i = 0; i < ids.length; i += 1) {
        for (let j = i + 1; j < ids.length; j += 1) {
          const a = positions.get(ids[i]), b = positions.get(ids[j]);
          const sa = sizes.get(ids[i]), sb = sizes.get(ids[j]);
          if (!a || !b || !sa || !sb) continue;
          const dx = b.x - a.x, dy = b.y - a.y;
          const minX = (sa.w + sb.w) / 2 + NODE_GAP;
          const minY = (sa.h + sb.h) / 2 + NODE_GAP;
          const ox = minX - Math.abs(dx);
          const oy = minY - Math.abs(dy);
          if (ox <= 0 || oy <= 0) continue;
          const aFixed = fixedIds.has(ids[i]), bFixed = fixedIds.has(ids[j]);
          if (aFixed && bFixed) continue;
          let px, py;
          if (ox < oy) {
            px = (dx >= 0 ? 1 : -1) * ox; py = 0;
          } else {
            px = 0; py = (dy >= 0 ? 1 : -1) * oy;
          }
          if (aFixed) { b.x += px; b.y += py; }
          else if (bFixed) { a.x -= px; a.y -= py; }
          else { a.x -= px / 2; a.y -= py / 2; b.x += px / 2; b.y += py / 2; }
          moved = true;
        }
      }
      if (!moved) break;
    }
  }


      return { infoStyle, svgEl, textUnits, wrapByUnits, thinkElapsedSeconds, formatDuration,
               measureNode, addTextBlock, addNodeTitle, relaxCollisions };
    }
  };
})();
