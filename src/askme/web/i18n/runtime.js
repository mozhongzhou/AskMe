/* AskMe frontend i18n runtime (zero-build, no DOM text scanning).
 *
 * - Language choice: ?lang= > localStorage["askme.lang"] > navigator.language > "en".
 * - Supported locales: en (fallback), zh-CN. Any non-Chinese browser language -> en.
 * - Static markup opts in with data-i18n / data-i18n-placeholder / data-i18n-title /
 *   data-i18n-aria-label. Dynamic UI code calls window.AskMeI18n.t(key, params).
 * - User-visible content produced by users or the collaborating Agent is never passed
 *   through t(): content language follows the user, UI language follows this locale.
 */
(function () {
  "use strict";
  var STORAGE_KEY = "askme.lang";
  var DEFAULT_LANG = "en";
  var SUPPORTED = { "zh-CN": true, "en": true };
  var LANG = "en";
  var MESSAGES = { "en": {}, "zh-CN": {} };
  var MISSING = {};

  function normalizeLang(raw) {
    var s = String(raw == null ? "" : raw).trim().toLowerCase();
    if (s === "zh" || s.indexOf("zh-") === 0 || s.indexOf("zh_") === 0) return "zh-CN";
    return "en";
  }

  function detectLang() {
    var q = null;
    try { q = new URLSearchParams(location.search).get("lang"); } catch (e) { q = null; }
    var saved = null;
    try { saved = localStorage.getItem(STORAGE_KEY); } catch (e) { saved = null; }
    var nav = "";
    try { nav = navigator.language || navigator.userLanguage || ""; } catch (e) { nav = ""; }
    var raw = q || saved || nav || DEFAULT_LANG;
    var lang = normalizeLang(raw);
    if (q) { try { localStorage.setItem(STORAGE_KEY, lang); } catch (e) { /* ignore */ } }
    return lang;
  }

  LANG = detectLang();
  try {
    document.documentElement.setAttribute("lang", LANG);
    document.documentElement.classList.add("i18n-loading");
  } catch (e) { /* ignore */ }

  var assetQuery = "";
  try {
    var scriptEl = document.currentScript;
    if (scriptEl && scriptEl.src) {
      var u = new URL(scriptEl.src, location.href);
      assetQuery = u.search || "";
    }
  } catch (e) { assetQuery = ""; }

  function fetchLocale(lang) {
    return fetch("/static/i18n/" + encodeURIComponent(lang) + ".json" + assetQuery, {
      credentials: "same-origin",
      headers: { "Accept": "application/json" },
    }).then(function (res) {
      if (!res.ok) throw new Error("HTTP " + res.status);
      return res.json();
    });
  }

  function loadLocales() {
    var jobs = [fetchLocale("en").then(function (d) { MESSAGES.en = d || {}; })];
    if (LANG !== "en") {
      jobs.push(fetchLocale(LANG).then(function (d) { MESSAGES[LANG] = d || {}; }));
    }
    return Promise.all(jobs).catch(function (err) {
      try { console.warn("[AskMe i18n] locale load failed:", err && err.message ? err.message : err); } catch (e) { /* ignore */ }
    });
  }

  function lookup(lang, key) {
    var primary = MESSAGES[lang] || {};
    if (Object.prototype.hasOwnProperty.call(primary, key)) return primary[key];
    var fallback = MESSAGES.en || {};
    if (Object.prototype.hasOwnProperty.call(fallback, key)) return fallback[key];
    return undefined;
  }

  function hasKey(key) {
    return typeof lookup(LANG, key) !== "undefined";
  }

  function formatMessage(value, params) {
    if (value === null || value === undefined) return "";
    var s = String(value);
    if (!params) return s;
    return s.replace(/\{(\w+)\}/g, function (_, name) {
      var v = params[name];
      return v === null || v === undefined ? "" : String(v);
    });
  }

  function selectPlural(value, params) {
    if (value && typeof value === "object") {
      var count = params && typeof params.count === "number" ? params.count : 0;
      var nf;
      try { nf = new Intl.PluralRules(LANG); } catch (e) { nf = null; }
      var category = nf ? nf.select(count) : (count === 1 ? "one" : "other");
      if (Object.prototype.hasOwnProperty.call(value, category)) return value[category];
      if (Object.prototype.hasOwnProperty.call(value, "other")) return value.other;
      var keys = Object.keys(value);
      return keys.length ? value[keys[0]] : "";
    }
    return value;
  }

  function t(key, params, fallback) {
    var value = lookup(LANG, key);
    if (value === undefined) {
      if (!MISSING[key]) {
        MISSING[key] = true;
        try { console.warn("[AskMe i18n] missing key:", key); } catch (e) { /* ignore */ }
      }
      return fallback !== undefined ? fallback : key;
    }
    return formatMessage(selectPlural(value, params), params);
  }

  function list(key, fallback) {
    var value = lookup(LANG, key);
    if (Array.isArray(value)) return value.slice();
    return Array.isArray(fallback) ? fallback.slice() : [];
  }

  function tn(key, count, params) {
    var p = {};
    if (params) {
      for (var k in params) if (Object.prototype.hasOwnProperty.call(params, k)) p[k] = params[k];
    }
    p.count = Number(count) || 0;
    return t(key, p);
  }

  function paramsOf(el) {
    var raw = el && el.getAttribute ? el.getAttribute("data-i18n-params") : null;
    if (!raw) return null;
    try { return JSON.parse(raw); } catch (e) { return null; }
  }

  function applyStatic(root) {
    var scope = root || document;
    scope.querySelectorAll("[data-i18n]").forEach(function (el) {
      var key = el.getAttribute("data-i18n");
      if (!key) return;
      var fallback = el.textContent;
      var text = t(key, paramsOf(el), fallback);
      if (el.tagName === "TITLE") {
        document.title = text;
      } else {
        el.textContent = text;
      }
    });
    [["data-i18n-placeholder", "placeholder"], ["data-i18n-title", "title"], ["data-i18n-aria-label", "aria-label"]].forEach(function (pair) {
      var attr = pair[0], target = pair[1];
      scope.querySelectorAll("[" + attr + "]").forEach(function (el) {
        var key = el.getAttribute(attr);
        if (!key) return;
        var fallback = el.getAttribute(target) || "";
        var text = t(key, paramsOf(el), fallback);
        el.setAttribute(target, text);
      });
    });
  }

  function setLang(lang) {
    var next = normalizeLang(lang);
    try { localStorage.setItem(STORAGE_KEY, next); } catch (e) { /* ignore */ }
    return next;
  }

  function switchLanguage() {
    var next = LANG === "zh-CN" ? "en" : "zh-CN";
    setLang(next);
    try {
      var u = new URL(location.href);
      if (u.searchParams.has("lang")) u.searchParams.delete("lang");
      history.replaceState(null, "", u.pathname + (u.search ? u.search : "") + u.hash);
    } catch (e) { /* ignore */ }
    location.reload();
  }

  function installToggles() {
    var slots = Array.prototype.slice.call(document.querySelectorAll("[data-lang-toggle]"));
    if (!slots.length) {
      var host = document.querySelector(".top-actions") || document.body;
      if (!host) return;
      var slot = document.createElement("span");
      slot.className = "lang-toggle-slot";
      slot.setAttribute("data-lang-toggle", "");
      host.appendChild(slot);
      slots = [slot];
    }
    slots.forEach(function (slot, idx) {
      if (slot.querySelector("button.lang-toggle")) return;
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ghost lang-toggle";
      btn.id = idx === 0 ? "btn-lang-toggle" : "btn-lang-toggle-" + idx;
      btn.textContent = LANG === "zh-CN" ? "EN" : "中文";
      var label = t(LANG === "zh-CN" ? "language.switchToEnglish" : "language.switchToChinese");
      btn.title = label;
      btn.setAttribute("aria-label", label);
      btn.addEventListener("click", switchLanguage);
      slot.appendChild(btn);
    });
  }

  function translateError(err) {
    if (!err) return t("common.requestFailed");
    var details = err.details && typeof err.details === "object" ? err.details : {};
    var params = details.params && typeof details.params === "object" ? details.params : null;
    if (details.message_key) {
      var mk = "error." + String(details.message_key);
      if (hasKey(mk)) return t(mk, params);
    }
    if (err.code) {
      var ck = "error.code." + String(err.code);
      if (hasKey(ck)) return t(ck, params);
    }
    return err.message || String(err) || t("common.requestFailed");
  }

  function formatDateTime(iso) {
    if (!iso) return "";
    var d = new Date(String(iso));
    if (isNaN(d.getTime())) return String(iso);
    try {
      return new Intl.DateTimeFormat(LANG, { dateStyle: "medium", timeStyle: "short" }).format(d);
    } catch (e) {
      return d.toLocaleString();
    }
  }

  function formatNumber(value) {
    var n = Number(value);
    if (!isFinite(n)) return String(value == null ? "" : value);
    try { return new Intl.NumberFormat(LANG).format(n); } catch (e) { return String(n); }
  }

  function formatDuration(seconds) {
    if (seconds === null || seconds === undefined) return t("duration.justNow");
    var sec = Math.max(0, Math.floor(Number(seconds) || 0));
    if (sec < 60) return tn("duration.seconds", sec);
    var m = Math.floor(sec / 60), s = sec % 60;
    if (s) return t("duration.minutesSeconds", { minutes: m, seconds: s });
    return tn("duration.minutes", m);
  }

  var domReady = document.readyState === "loading"
    ? new Promise(function (resolve) { document.addEventListener("DOMContentLoaded", resolve, { once: true }); })
    : Promise.resolve();

  var ready = Promise.all([loadLocales(), domReady]).then(function () {
    try {
      applyStatic(document);
      installToggles();
    } catch (e) {
      try { console.warn("[AskMe i18n] init failed:", e && e.message ? e.message : e); } catch (_) { /* ignore */ }
    }
    try { document.documentElement.classList.remove("i18n-loading"); } catch (e) { /* ignore */ }
  });

  // Safety: never leave the page hidden if something goes wrong before ready resolves.
  try {
    window.setTimeout(function () {
      try { document.documentElement.classList.remove("i18n-loading"); } catch (e) { /* ignore */ }
    }, 2500);
  } catch (e) { /* ignore */ }

  window.AskMeI18n = {
    lang: LANG,
    supported: Object.keys(SUPPORTED),
    ready: ready,
    t: t,
    tn: tn,
    list: list,
    has: hasKey,
    applyStatic: applyStatic,
    translateError: translateError,
    formatDateTime: formatDateTime,
    formatNumber: formatNumber,
    formatDuration: formatDuration,
    setLang: setLang,
    switchLanguage: switchLanguage,
    normalizeLang: normalizeLang,
    detectLang: detectLang,
  };
})();