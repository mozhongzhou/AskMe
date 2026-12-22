#!/usr/bin/env python3
"""Static i18n checks for the AskMe workbench (zero-build, key-based dictionaries).

Checks:
- en.json / zh-CN.json parity, non-empty values, matching placeholders/plural branches;
- every data-i18n* key in workbench.html and every literal t()/tn()/translate() key in JS exists;
- no CJK string literals remain in workbench.html or workbench*.js (dictionary files excluded);
- required enum / strategy / workspace / method / result-section keys are present;
- backend error message_key values exist as ``error.<key>``;
- runtime module does not use DOM text scanning (no MutationObserver).

Exit code 0 on success, 1 on findings.
"""
from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "src" / "askme" / "web"
CJK = re.compile(r"[\u4e00-\u9fff]")
PLACEHOLDER = re.compile(r"\{([a-zA-Z0-9_]+)\}")
DATA_ATTR = re.compile(r'data-i18n(?:-[a-z-]+)?="([^"]+)"')
T_CALL = re.compile(r'(?:\bI18n\.(?:t|tn)|(?<![\w.])t|(?<![\w.])tn|translate)\(\s*"([A-Za-z0-9_.-]+)"')
ALLOWED_CJK_LITERALS = {"中文"}  # language toggle label in runtime.js


def _placeholders(value) -> set[str]:
    if isinstance(value, dict):
        out: set[str] = set()
        for sub in value.values():
            out |= set(PLACEHOLDER.findall(str(sub)))
        return out
    return set(PLACEHOLDER.findall(str(value)))


def _shape(value):
    if isinstance(value, dict):
        return {"plural": sorted(value.keys())}
    return "string"


def _strip_js_comments(src: str) -> str:
    out = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c in ('"', "'", "`"):
            q = c
            out.append(c)
            i += 1
            while i < n:
                ch = src[i]
                out.append(ch)
                if ch == "\\" and i + 1 < n:
                    out.append(src[i + 1])
                    i += 2
                    continue
                i += 1
                if ch == q:
                    break
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _js_string_literals(src: str) -> list[str]:
    cleaned = _strip_js_comments(src)
    lits: list[str] = []
    i, n = 0, len(cleaned)
    while i < n:
        c = cleaned[i]
        if c in ('"', "'", "`"):
            q = c
            j = i + 1
            buf = []
            while j < n:
                ch = cleaned[j]
                if ch == "\\":
                    buf.append(cleaned[j:j + 2])
                    j += 2
                    continue
                if ch == q:
                    break
                buf.append(ch)
                j += 1
            if j < n and cleaned[j] == q:
                lits.append("".join(buf))
                i = j + 1
                continue
        i += 1
    return lits


def _enum_values(path: Path, class_name: str) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            out = []
            for item in node.body:
                if isinstance(item, ast.Assign) and isinstance(item.value, ast.Constant) and isinstance(item.value.value, str):
                    out.append(item.value.value)
            return out
    return []


def required_dynamic_keys() -> set[str]:
    keys: set[str] = set()
    enums = ROOT / "src" / "askme" / "domain" / "enums.py"
    for v in _enum_values(enums, "QuestionStatus"):
        keys.add(f"question.status.{v}")
    for v in _enum_values(enums, "ExitKind"):
        keys.add(f"answer.exitKind.{v}")
    keys.add("answer.exitKind.ANSWER")
    for v in _enum_values(enums, "InfoNodeKind"):
        keys.add(f"info.kind.{v}")
    keys.add("info.kind.generic")
    for v in ("SUPPORTED_BY_EVIDENCE", "REFUTED_BY_EVIDENCE", "DISPUTED_OR_CONDITIONAL", "INSUFFICIENT_INFO", "USER_ASSUMPTION_NOT_FACT"):
        keys.add(f"premise.status.{v}")
    for v in ("LOGICAL_INCONSISTENCY", "SCOPE_MISMATCH", "TEMPORAL_CHANGE", "VAGUE_EXPRESSION", "VALUE_TENSION"):
        keys.add(f"conflict.kind.{v}")
    for v in ("OPEN", "EXPLAINED_UNRESOLVED", "RESOLVED", "DISMISSED"):
        keys.add(f"conflict.status.{v}")
    for v in ("REFINES", "DEPENDS_ON", "CONTRADICTS", "PARALLEL", "DUPLICATES"):
        keys.add(f"question.relation.{v}")
    for v in ("handoff", "coach", "custom"):
        keys.add(f"questioning.method.{v}.label")
        keys.add(f"questioning.method.{v}.hint")
    for v in ("handoff", "coach"):
        keys.add(f"task.mode.{v}")
    for v in ("brainstorm", "deliberation"):
        keys.add(f"interview.mode.{v}")
        keys.add(f"task.meta.interviewMode.{v}")
    for wid in ("ws_default_work", "ws_default_learn", "ws_default_create", "ws_default_life", "ws_default_other"):
        keys.add(f"workspace.default.{wid}.name")
        keys.add(f"workspace.default.{wid}.description")
    for mode in ("handoff", "coach"):
        keys.add(f"result.section.{mode}.task_restatement")
        for v in ("evidence_supported", "user_preferences", "user_constraints", "assumptions",
                  "open_questions", "conflicts_and_conditions", "recommendations", "next_steps", "sources_and_versions"):
            keys.add(f"result.section.{mode}.{v}")
    for v in ("WAITING_FOR_ANALYSIS", "QUEUED", "CLAIMED", "GENERATING", "READY", "FAILED", "STALE", "CANCELLED", "CURRENT", "SUPERSEDED"):
        keys.add(f"result.status.{v}")
    for v in ("MASTERED", "PARTIAL", "NOT_YET", "UNKNOWN"):
        keys.add(f"learning.verdict.{v}")
    for v in ("CONTINUE", "DEEPER", "HINT", "REVIEW", "RETRY", "COMPLETE", "NONE"):
        keys.add(f"learning.move.{v}")
    for v in ("answer", "retry", "review", "continue"):
        keys.add(f"learning.planAction.{v}")
    for v in ("progress", "progressWithTotal", "mastered", "partial", "notYet", "unanswered",
              "casesCompleted", "pairsCompleted", "inquiryRounds", "milestonesCompleted", "questions",
              "concepts", "relations", "relationTypes", "recentTags", "interleaveRounds", "drillRounds",
              "teachRounds", "passCount", "passName1", "passName2", "passName3", "stageMastered",
              "maxScaffold", "reflectionRounds", "metacognitionPhase1", "metacognitionPhase2",
              "metacognitionPhase3", "metacognitionPhase4", "dueReviews", "scheduledReviews",
              "pendingPrereq", "revisitReady", "frontier", "passed", "rawMastered", "attempts"):
        keys.add(f"learning.chip.{v}")
    for v in ("CONCEPT", "CALC", "READING", "PREREQ", "EXPRESSION", "TIME", "NONE"):
        keys.add(f"learning.chip.errorTag.{v}")
    for v in ("openActive", "prereqAllMasteredRetry", "prereqStartLeaf", "masteryRetest",
              "scaffoldMinHint", "socraticOneCoreProbe", "feynmanExplainAloud",
              "paper3PassCurrent1", "paper3PassCurrent2", "paper3PassCurrent3",
              "examDrillByError", "examDrillKeepRhythm", "conceptExpandRelated", "interleaveSwitchType",
              "metacognitionPhase1", "metacognitionPhase2", "metacognitionPhase3", "metacognitionPhase4",
              "retrievalDueReview", "retrievalSchedule"):
        keys.add(f"learning.reason.{v}")
    # learning strategy plan chip keys and recommendation reason codes from module files
    for py in sorted((ROOT / "src" / "askme" / "application" / "learning_strategies").glob("*.py")):
        src = py.read_text(encoding="utf-8")
        for raw in re.findall(r'chip_spec\(\s*"([A-Za-z0-9_]+)"', src):
            keys.add(f"learning.chip.{raw}")
        for raw in re.findall(r'reason_code\s*=\s*"([A-Za-z0-9_]+)"', src):
            keys.add(f"learning.reason.{raw}")
        for line in src.splitlines():
            if "reason_code=" in line and "if " in line:
                for raw in re.findall(r'"([A-Za-z0-9_]+)"', line):
                    if raw not in ("answer", "review", "retry", "continue"):
                        keys.add(f"learning.reason.{raw}")
    # every contract error code must have a generic localized fallback
    errors_src = (ROOT / "src" / "askme" / "errors.py").read_text(encoding="utf-8")
    for raw in re.findall(r'code = "([A-Z_]+)"', errors_src):
        keys.add(f"error.code.{raw}")
    # learning strategy catalog fields from module files
    for py in sorted((ROOT / "src" / "askme" / "application" / "learning_strategies").glob("*.py")):
        m = re.search(r"id='([a-z0-9_]+)'", py.read_text(encoding="utf-8"))
        if m:
            sid = m.group(1)
            for field in ("name", "tagline", "description", "icon", "bestFor", "loop"):
                keys.add(f"learning.strategy.{sid}.{field}")
    return keys


def backend_message_keys() -> set[str]:
    keys: set[str] = set()
    pattern = re.compile(r'(?:i18n_details|message_key"\s*:)\s*\(?"([A-Za-z0-9_.-]+)"')
    for py in (ROOT / "src" / "askme").rglob("*.py"):
        text = py.read_text(encoding="utf-8")
        for m in pattern.finditer(text):
            keys.add(m.group(1))
    return keys


def check() -> list[str]:
    findings: list[str] = []
    en = json.loads((WEB / "i18n" / "en.json").read_text(encoding="utf-8"))
    zh = json.loads((WEB / "i18n" / "zh-CN.json").read_text(encoding="utf-8"))
    if set(en) != set(zh):
        findings.append(f"locale key mismatch: only-en={sorted(set(en)-set(zh))[:10]} only-zh={sorted(set(zh)-set(en))[:10]}")
    for key in sorted(set(en) & set(zh)):
        if not str(en[key]).strip() or not str(zh[key]).strip():
            findings.append(f"empty value for {key}")
        if _placeholders(en[key]) != _placeholders(zh[key]):
            findings.append(f"placeholder mismatch for {key}: en={sorted(_placeholders(en[key]))} zh={sorted(_placeholders(zh[key]))}")

    html = (WEB / "workbench.html").read_text(encoding="utf-8")
    referenced = set(DATA_ATTR.findall(html))
    if CJK.search(html):
        findings.append("workbench.html still contains CJK source text")
    for js in sorted(WEB.glob("workbench*.js")) + sorted((WEB / "i18n").glob("*.js")):
        src = js.read_text(encoding="utf-8")
        for key in T_CALL.findall(src):
            if not key.endswith("."):
                referenced.add(key)
        for lit in _js_string_literals(src):
            if CJK.search(lit) and lit not in ALLOWED_CJK_LITERALS:
                findings.append(f"CJK string literal in {js.relative_to(ROOT)}: {lit[:60]!r}")
    if "MutationObserver" in (WEB / "i18n" / "runtime.js").read_text(encoding="utf-8"):
        findings.append("runtime.js must not use MutationObserver DOM scanning")
    for key in sorted(referenced):
        if key not in en:
            findings.append(f"missing en key referenced by UI: {key}")
        if key not in zh:
            findings.append(f"missing zh key referenced by UI: {key}")
    for key in sorted(required_dynamic_keys()):
        if key not in en or key not in zh:
            findings.append(f"missing required dynamic key: {key}")
    for mk in sorted(backend_message_keys()):
        key = "error." + mk
        if key not in en or key not in zh:
            findings.append(f"missing locale key for backend message_key {mk!r} (expected {key})")

    # server-side markdown locale keys
    sys.path.insert(0, str(ROOT / "src"))
    try:
        from askme import i18n as server_i18n  # type: ignore
        for key, entry in server_i18n._MESSAGES.items():
            if set(entry) != set(server_i18n.SUPPORTED_LANGS):
                findings.append(f"server locale entry missing languages: {key}")
    except Exception as exc:  # pragma: no cover
        findings.append(f"could not import askme.i18n: {exc}")
    return findings


def main() -> int:
    findings = check()
    if findings:
        print("I18N CHECK FAILED")
        for f in findings:
            print(" -", f)
        print(f"{len(findings)} finding(s)")
        return 1
    print("i18n check OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())