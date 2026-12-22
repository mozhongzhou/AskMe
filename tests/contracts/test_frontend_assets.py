"""Automated HTML/JS asset checks for the modular workbench UI."""
from __future__ import annotations

import json
import re
import shutil
import subprocess

from askme.config import PROJECT_ROOT

WEB = PROJECT_ROOT / "src" / "askme" / "web"
SCRIPTS = [
    ("i18n/runtime.js", "window.AskMeI18n"),
    ("workbench-math.js", "window.AskMeMath"),
    ("workbench-graph-core.js", "window.AskMeGraphCore"),
    ("workbench-results.js", "window.AskMeResults"),
    ("workbench-learning.js", "window.AskMeLearningUI"),
    ("workbench.js", None),
]
REQUIRED_IDS = {
    "btn-learning", "learning-backdrop", "learning-cards", "learning-detail",
    "btn-recommend-strategy", "learning-ai-result", "btn-apply-learning",
    "learning-modifiers", "learning-modifier-chips",
    "btn-learning-plan", "learning-plan-backdrop", "learning-plan-tree",
    "learning-plan-more", "btn-load-more-plan", "learning-plan-summary", "learning-plan-rec",
    "focus-strategy-signal", "focus-prereq-hint", "btn-retry-parent",
    "newtask-learning-strategy", "btn-result", "result-backdrop", "btn-gen-result",
    "info-detail-backdrop", "btn-info-toggle", "btn-info-promote",
    "focus-premise-checks", "focus-conflicts",
    "info-detail-conflicts-section", "info-detail-conflicts",
    "newtask-coach-path",
}


def _html() -> str:
    return (WEB / "workbench.html").read_text(encoding="utf-8")


def test_workbench_html_ids_unique_and_required_present():
    html = _html()
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids)), "duplicate element ids in workbench.html"
    missing = REQUIRED_IDS - set(ids)
    assert not missing, f"required UI ids missing: {sorted(missing)}"


def test_workbench_scripts_load_in_module_order_with_same_version():
    html = _html()
    srcs = re.findall(r'<script src="([^"]+)"', html)
    app_scripts = [s for s in srcs if "/static/workbench" in s or "/static/i18n/" in s]
    expected_paths = [f"/static/{name}" for name, _ in SCRIPTS]
    assert [s.split("?", 1)[0] for s in app_scripts] == expected_paths
    versions = {s.split("?v=", 1)[1] for s in app_scripts if "?v=" in s}
    css_versions = set(re.findall(r'/static/workbench(?:\.min)?\.css\?v=([0-9.]+)', html))
    assert len(versions) == 1 and versions <= css_versions, f"asset versions out of sync: js={versions} css={css_versions}"


def test_workbench_js_modules_and_dom_references():
    html = _html()
    ids = set(re.findall(r'\bid="([^"]+)"', html))
    js_all = []
    for name, global_name in SCRIPTS:
        path = WEB / name
        assert path.exists(), f"missing frontend module {name}"
        text = path.read_text(encoding="utf-8")
        js_all.append(text)
        if global_name:
            assert global_name in text, f"{name} must expose {global_name}"
    workbench = (WEB / "workbench.js").read_text(encoding="utf-8")
    for name, _ in SCRIPTS[:-1]:
        assert f"window.AskMe" in workbench  # attach calls
    assert "window.AskMeMath.attach" in workbench
    assert "window.AskMeLearningUI.attach" in workbench
    assert "window.AskMeResults.attach" in workbench
    assert "window.AskMeGraphCore.attach" in workbench
    # Static $("id") references should resolve to real DOM ids (except known dynamic nodes).
    dynamic_ok = {"btn-retry-agent", "graph-empty"}
    refs = set(re.findall(r'\$\("([A-Za-z0-9_-]+)"\)', "\n".join(js_all)))
    missing = refs - ids - dynamic_ok
    assert not missing, f"JS references missing DOM ids: {sorted(missing)}"


def test_frontend_modules_syntax_check():
    node = shutil.which("node")
    if not node:
        return
    for name, _ in SCRIPTS:
        res = subprocess.run([node, "--check", str(WEB / name)], capture_output=True, text=True)
        assert res.returncode == 0, f"node --check failed for {name}: {res.stderr[:300]}"


def test_learning_ui_html_has_modal_and_plan_controls():
    html = _html()
    assert html.index("workbench-math.js") < html.index("workbench-learning.js") < html.index("workbench.js")
    assert 'id="learning-plan-more"' in html and 'id="btn-load-more-plan"' in html
    assert 'id="focus-strategy-signal"' in html and 'id="btn-retry-parent"' in html
    assert 'data-i18n="learning.ai.button"' in html
    zh = (WEB / "i18n" / "zh-CN.json").read_text(encoding="utf-8")
    assert "AI 帮我选学习模式" in zh


def test_workbench_i18n_auto_language_and_toggle():
    html = _html()
    runtime = (WEB / "i18n" / "runtime.js").read_text(encoding="utf-8")
    assert html.index("i18n/runtime.js") < html.index("workbench-math.js")
    assert "data-i18n=" in html and "data-lang-toggle" in html
    for needle in ("navigator.language", "askme.lang", "btn-lang-toggle", "data-i18n", "language.switchToChinese"):
        assert needle in runtime, f"i18n runtime missing {needle}"
    # No runtime DOM scanning: the old MutationObserver approach was replaced by explicit keys.
    assert "MutationObserver" not in runtime
    en = json.loads((WEB / "i18n" / "en.json").read_text(encoding="utf-8"))
    zh = json.loads((WEB / "i18n" / "zh-CN.json").read_text(encoding="utf-8"))
    assert set(en) == set(zh) and len(en) > 400
    assert en["app.title"] == "AskMe · Interview Workbench"
    assert zh["app.title"] == "AskMe · 访谈工作台"


def test_workbench_displays_premise_checks_and_conflicts():
    html = _html()
    js = (WEB / "workbench.js").read_text(encoding="utf-8")
    css = (WEB / "workbench.css").read_text(encoding="utf-8")
    assert 'id="focus-premise-checks"' in html and 'id="focus-conflicts"' in html
    assert 'id="info-detail-conflicts-section"' in html and 'id="info-detail-conflicts"' in html
    zh = (WEB / "i18n" / "zh-CN.json").read_text(encoding="utf-8")
    for key in ("premise.status.SUPPORTED_BY_EVIDENCE", "premise.status.USER_ASSUMPTION_NOT_FACT",
                "conflict.kind.LOGICAL_INCONSISTENCY", "conflict.kind.SCOPE_MISMATCH",
                "conflict.status.EXPLAINED_UNRESOLVED"):
        assert key in zh, f"missing enum label {key}"
    assert "renderAnalysisChecks" in js and "renderInfoNodeConflicts" in js
    assert "conflictRefLabel" in js and "buildConflictRow" in js
    assert ".analysis-checks" in css and ".analysis-conflicts" in css and ".check-tag" in css


def test_coach_material_supports_pdf_upload_and_local_path():
    html = _html()
    js = (WEB / "workbench.js").read_text(encoding="utf-8")
    assert 'id="newtask-coach-path"' in html
    assert 'id="newtask-coach-file"' in html
    assert ".pdf" in html and "application/pdf" in html
    assert "/api/v1/panel/coach/extract" in js
    assert "coach_material_path" in js and "newtask-coach-path" in js


def test_graph_core_module_has_no_undefined_closure_constants(tmp_path):
    """Regression: graph-core is a separate script now; svgEl/relaxCollisions used to
    reference SVG_NS/NODE_GAP from workbench.js's IIFE closure and crashed renderGraph."""
    node = shutil.which("node")
    if not node:
        return
    harness = tmp_path / "graph_core_smoke.cjs"
    core_path = str(WEB / "workbench-graph-core.js")
    harness.write_text(
        """
const fs = require("fs");
const vm = require("vm");
const corePath = process.argv[2];
global.window = { setInterval: () => 0 };
global.document = {
  querySelectorAll: () => [],
  createElementNS: (ns, tag) => ({
    ns, tag, attrs: {}, style: {},
    setAttribute(k, v) { this.attrs[k] = String(v); },
    appendChild() {},
  }),
};
vm.runInThisContext(fs.readFileSync(corePath, "utf8"), { filename: corePath });
const core = window.AskMeGraphCore.attach({
  escapeText: (v) => String(v == null ? "" : v),
  HAS_MATH_RE: /\\$/,
  measureMathHeight: () => 24,
  renderMathText: () => {},
});
const g = core.svgEl("g", { class: "x" });
if (g.ns !== "http://www.w3.org/2000/svg") throw new Error("bad svg ns: " + g.ns);
const sz = core.measureNode({ type: "Question", label: "测试节点" });
if (!(sz.w > 0 && sz.h > 0 && sz.lines.length)) throw new Error("measureNode failed");
const pos = new Map([["a", { x: 0, y: 0 }], ["b", { x: 0, y: 0 }]]);
const sizes = new Map([["a", { w: 40, h: 40 }], ["b", { w: 40, h: 40 }]]);
core.relaxCollisions(pos, sizes, new Set(["a"]));
if (pos.get("a").x !== 0 || pos.get("a").y !== 0) throw new Error("fixed node moved");
if (!(pos.get("b").x !== 0 || pos.get("b").y !== 0)) throw new Error("collision not relaxed");
console.log("graph-core smoke OK");
""",
        encoding="utf-8",
    )
    res = subprocess.run([node, str(harness), core_path], capture_output=True, text=True)
    assert res.returncode == 0, f"graph-core runtime smoke failed: {res.stderr[:500]}"


def test_learning_modifier_only_change_is_detected(tmp_path):
    node = shutil.which("node")
    if not node:
        return
    harness = tmp_path / "learning_smoke.cjs"
    js_path = str(WEB / "workbench-learning.js")
    harness.write_text(
        """
const fs = require("fs");
const vm = require("vm");
global.window = { AskMeI18n: { t: (k, p, f) => f !== undefined ? f : k, tn: (k, c, p, f) => f !== undefined ? f : k, list: (k, f) => f || [], has: () => false, formatDateTime: (v) => v, translateError: (e) => (e && e.message) || "" } };
const $ = () => ({ addEventListener() {}, hidden: true, value: "", replaceChildren() {}, appendChild() {} });
vm.runInThisContext(fs.readFileSync(process.argv[2], "utf8"), { filename: process.argv[2] });
const ui = window.AskMeLearningUI.attach({
  S: {}, $, api: async () => ({}), toast: () => {}, openFocus: () => {}, refreshBundle: async () => {},
});
const f = ui.learningSelectionDiffers;
if (typeof f !== "function") throw new Error("learningSelectionDiffers not exported");
if (!f("paper_3pass", ["socratic"], "paper_3pass", [])) throw new Error("modifier-only change not detected");
if (!f("paper_3pass", ["socratic"], "adaptive", [])) throw new Error("primary strategy change not detected");
if (f("paper_3pass", ["socratic", "feynman_teachback"], "paper_3pass", ["feynman_teachback", "socratic"]))
  throw new Error("same modifier set flagged as changed");
if (f("paper_3pass", [], "paper_3pass", [])) throw new Error("identical empty selection flagged as changed");
console.log("learning smoke OK");
""",
        encoding="utf-8",
    )
    res = subprocess.run([node, str(harness), js_path], capture_output=True, text=True)
    assert res.returncode == 0, f"learning module smoke failed: {res.stderr[:500]}"
