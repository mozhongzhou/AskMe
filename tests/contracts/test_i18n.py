"""Contract tests for the key-based i18n system and server-side Markdown locale."""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

from askme.config import PROJECT_ROOT
from askme.i18n import result_markdown_title, result_section_title, tr

WEB = PROJECT_ROOT / "src" / "askme" / "web"
SCRIPTS = PROJECT_ROOT / "scripts"


def _load_checker():
    path = SCRIPTS / "check_i18n.py"
    spec = importlib.util.spec_from_file_location("askme_check_i18n", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_static_i18n_check_passes():
    findings = _load_checker().check()
    assert not findings, "\n".join(findings)


def test_locale_files_are_valid_and_parity():
    en = json.loads((WEB / "i18n" / "en.json").read_text(encoding="utf-8"))
    zh = json.loads((WEB / "i18n" / "zh-CN.json").read_text(encoding="utf-8"))
    assert set(en) == set(zh)
    assert en["task.deleteConfirm"].startswith("Delete task")
    assert zh["task.deleteConfirm"].startswith("删除任务")
    assert en["learning.chip.errorTag.CALC"] == "Calculation error: {count}"
    assert zh["learning.chip.errorTag.CALC"] == "计算失误 {count}"


def test_no_dom_scanning_runtime_contract():
    runtime = (WEB / "i18n" / "runtime.js").read_text(encoding="utf-8")
    assert "MutationObserver" not in runtime
    html = (WEB / "workbench.html").read_text(encoding="utf-8")
    assert "data-i18n=" in html and "data-lang-toggle" in html
    assert "workbench-i18n.js" not in html


def test_runtime_language_detection_and_formatting_in_node(tmp_path):
    node = shutil.which("node")
    if not node:
        return
    harness = tmp_path / "i18n_runtime_smoke.cjs"
    harness.write_text(
        r"""
const fs = require("fs");
const vm = require("vm");
const path = require("path");
const web = process.argv[2];

function makeEnv(opts) {
  opts = opts || {};
  const store = new Map();
  if (opts.saved) store.set("askme.lang", opts.saved);
  const classes = new Set(["i18n-loading"]);
  const warnings = [];
  const sandbox = {
    console: { warn: (...a) => warnings.push(a.join(" ")) },
    URL, URLSearchParams, Intl, Promise, setTimeout, clearTimeout,
    location: {
      search: opts.search || "",
      href: "http://127.0.0.1:18741/workbench" + (opts.search || ""),
      pathname: "/workbench", hash: "",
    },
    localStorage: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k),
    },
    navigator: { language: opts.nav || "en-US" },
    history: { replaceState: () => {} },
    document: {
      readyState: "complete",
      currentScript: { src: "http://127.0.0.1:18741/static/i18n/runtime.js?v=7.61" },
      documentElement: {
        setAttribute: () => {},
        classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c) },
      },
      title: "",
      addEventListener: () => {},
      querySelectorAll: () => [],
      querySelector: () => null,
      getElementById: () => null,
      createElement: () => ({ addEventListener: () => {}, setAttribute: () => {}, appendChild: () => {} }),
      body: { appendChild: () => {} },
    },
    fetch: (url) => {
      const name = path.basename(String(url).split("?")[0]);
      const file = path.join(web, "i18n", name);
      if (!fs.existsSync(file)) return Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) });
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(JSON.parse(fs.readFileSync(file, "utf8"))) });
    },
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(path.join(web, "i18n", "runtime.js"), "utf8"), sandbox, { filename: "runtime.js" });
  return { sandbox, store, classes, warnings };
}

(async () => {
  const out = {};
  const e = makeEnv({ nav: "en-US" });
  await e.sandbox.AskMeI18n.ready;
  const I = e.sandbox.AskMeI18n;
  out.langEn = I.lang;
  out.loadingRemovedEn = !e.classes.has("i18n-loading");
  out.summary = I.t("task.meta.summary", {
    mode: "Handoff (Plan)", status: "OPEN", branches: I.tn("task.meta.directions", 2),
    active: I.tn("task.meta.awaiting", 0), questions: I.tn("task.meta.questions", 1),
    info: I.tn("task.meta.infoCount", 3), interview: I.t("task.meta.interviewMode.brainstorm"),
  });
  out.plural1 = I.tn("task.meta.directions", 1);
  out.plural2 = I.tn("task.meta.directions", 3);
  out.fallback = I.t("does.not.exist", null, "fallback text");
  out.errKey = I.translateError({ code: "SCHEMA_VIOLATION", details: { message_key: "workspace.nameRequired" } });
  out.errParams = I.translateError({ code: "SCHEMA_VIOLATION", details: { message_key: "material.tooLarge", params: { limitMb: 15 } } });
  out.errCode = I.translateError({ code: "STALE_REVISION", details: {} });
  out.errRaw = I.translateError({ code: "SOMETHING_ELSE", message: "raw message", details: {} });
  out.dur65 = I.formatDuration(65);
  out.dur3 = I.formatDuration(3);
  out.dateHasYear = /2026/.test(I.formatDateTime("2026-12-23T04:00:00.000Z"));
  out.chipEnhancer = I.t("learning.chip.mastered", { count: 2 });

  const z = makeEnv({ nav: "zh-CN" });
  await z.sandbox.AskMeI18n.ready;
  const Z = z.sandbox.AskMeI18n;
  out.langZh = Z.lang;
  out.zhTitle = Z.t("app.title");
  out.zhPlural = Z.tn("task.meta.directions", 3);
  out.zhChip = Z.t("learning.chip.errorTag.CALC", { count: 1 });

  const q = makeEnv({ search: "?lang=en", saved: "zh-CN", nav: "zh-CN" });
  await q.sandbox.AskMeI18n.ready;
  out.queryLang = q.sandbox.AskMeI18n.lang;
  out.querySaved = q.store.get("askme.lang");

  const f = makeEnv({ nav: "fr-FR" });
  await f.sandbox.AskMeI18n.ready;
  out.frFallback = f.sandbox.AskMeI18n.lang;

  console.log(JSON.stringify(out));
})();
""",
        encoding="utf-8",
    )
    res = subprocess.run([node, str(harness), str(WEB)], capture_output=True, text=True)
    assert res.returncode == 0, f"node harness failed: {res.stderr[:800]}"
    out = json.loads(res.stdout.strip().splitlines()[-1])
    assert out["langEn"] == "en"
    assert out["loadingRemovedEn"] is True
    assert out["summary"] == "Handoff (Plan) · OPEN · 2 directions · 0 awaiting answer · 1 question · 3 info items · Brainstorm mode"
    assert out["plural1"] == "1 direction" and out["plural2"] == "3 directions"
    assert out["fallback"] == "fallback text"
    assert out["errKey"] == "Enter a workspace name first"
    assert out["errParams"] == "File too large (limit 15 MB); trim to the part you need and try again"
    assert out["errCode"] == "The task changed; the latest state has been refreshed."
    assert out["errRaw"] == "raw message"
    assert out["dur65"] == "1m 5s" and out["dur3"] == "3s"
    assert out["dateHasYear"] is True
    assert out["chipEnhancer"] == "2 mastered"
    assert out["langZh"] == "zh-CN" and out["zhTitle"] == "AskMe · 访谈工作台"
    assert out["zhPlural"] == "3 个方向"
    assert out["zhChip"] == "计算失误 1"
    assert out["queryLang"] == "en" and out["querySaved"] == "en"
    assert out["frFallback"] == "en"


def test_server_markdown_locale_helpers():
    assert result_markdown_title("handoff", "zh-CN") == "# AskMe 执行交接包"
    assert result_markdown_title("handoff", "en") == "# AskMe Execution Handoff Package"
    assert result_markdown_title("coach", "en") == "# AskMe Learning Diagnosis Report"
    assert result_section_title("coach", "open_questions", "en") == "Misconceptions & knowledge gaps"
    assert result_section_title("handoff", "evidence_supported", "zh-CN") == "已确认事实"
    assert tr("en", "export.includesRaw", value=tr("en", "export.yes")) == "- Includes raw user quotes: yes"

    from askme.adapters.export.markdown import render_markdown

    data = {
        "task": {"head_question": "Q?", "task_id": "task_x"},
        "exported_at": "2026-12-23T00:00:00Z",
        "task_revision": 3,
        "policy": {"policy_id": "general-balanced", "policy_version": "1.0.0"},
        "preset": "conclusion",
        "include_raw_quotes": False,
        "coverage": {"touched_areas": ["scope"], "open_questions": ["budget?"]},
        "info_nodes": [],
        "conflicts": [],
        "questions": [],
        "answers": [],
        "raw_quotes": [],
        "events": [],
    }
    zh_md = render_markdown(data, lang="zh-CN")
    en_md = render_markdown(data, lang="en")
    assert "# AskMe 导出：Q?" in zh_md and "## 任务概览" in zh_md
    assert "# AskMe export: Q?" in en_md and "## Task overview" in en_md
    assert "Includes raw user quotes: no" in en_md