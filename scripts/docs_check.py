#!/usr/bin/env python3
"""Documentation and repository consistency checks (stdlib only).

Checks:
- public docs under docs/ are indexed from docs/README.md or a section index;
- relative Markdown links and backticked repository paths resolve;
- public docs/config do not reference internal paths (except the gitignored note);
- public doc filenames follow the naming rules;
- docs/internal is not tracked by git;
- version consistency: pyproject, __version__, CHANGELOG, README, plugin, workbench assets;
- MCP exposed tool counts mentioned in docs match schemas/mcp-tools.v1.json;
- migration numbering is contiguous;
- no hard-coded pytest pass counts in docs.

Exit code 0 on success, 1 on findings.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"

PATH_PREFIXES = (
    "docs/", "src/", "tests/", "scripts/", "schemas/", "migrations/",
    "policies/", "integrations/", "plugin/", "skills/", "examples/",
)
INTERNAL_REF_RE = re.compile(r"docs/internal(?:/|\b)")
LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
BACKTICK_RE = re.compile(r"`([^`\n]+)`")
PASSED_RE = re.compile(r"\b\d+\s+passed\b")
VERSION_HEADING_RE = re.compile(r"^##\s+\[([^\]]+)\]", re.MULTILINE)
ASSET_VERSION_RE = re.compile(r"\?v=([A-Za-z0-9._-]+)")

# Files that may contain docs/internal wording solely to explain the ignored directory.
INTERNAL_ALLOWED_FILES = {
    "docs/README.md",
    "docs/contributing/docs-style-guide.md",
    "docs/contributing/release-checklist.md",
    "CONTRIBUTING.md",
    "AGENTS.md",
    ".gitignore",
    "scripts/privacy_scan.py",
    "scripts/docs_check.py",
}


def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _tracked_files() -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True,
        ).stdout.decode("utf-8", "replace")
        return [ROOT / p for p in out.split("\0") if p]
    except Exception:
        return []


def _public_docs() -> list[Path]:
    out = []
    if not DOCS.is_dir():
        return out
    for p in sorted(DOCS.rglob("*.md")):
        rel = _rel(p)
        if rel.startswith("docs/internal/"):
            continue
        out.append(p)
    return out


def _strip_fragment(target: str) -> str:
    target = target.strip()
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1]
    return target.split("#", 1)[0].split("?", 1)[0]


def _resolve_link(src: Path, target: str) -> Path:
    t = _strip_fragment(target)
    if not t or t.startswith("http://") or t.startswith("https://") or t.startswith("mailto:"):
        return src
    if "://" in t:
        return src
    t = t.lstrip("/")
    return (src.parent / t).resolve()


def _looks_like_path(token: str) -> bool:
    if "::" in token:
        token = token.split("::", 1)[0]
    if not token.startswith(PATH_PREFIXES):
        return False
    if any(ch in token for ch in "*<>{}"):
        return False
    if token.startswith("docs/internal"):
        return False
    # Skip placeholders and patterns.
    if "::" in token:
        token = token.split("::", 1)[0]
    if "..." in token or "NNN" in token or "000N" in token or " " in token or "\t" in token:
        return False
    if token.endswith("/"):
        token = token[:-1]
    return bool(token)


def _path_exists(token: str) -> bool:
    token = token.strip().rstrip("/")
    if not token:
        return True
    # Drop trailing punctuation that is sometimes inside code spans.
    token = token.rstrip(".,;:")
    return (ROOT / token).exists()


def _public_text_files() -> list[Path]:
    files: list[Path] = []
    for p in _tracked_files():
        if not p.exists() or p.is_dir():
            continue
        rel = _rel(p)
        if rel.startswith(("docs/internal/", "scratch/", "dist/", ".git/")):
            continue
        if p.suffix.lower() in {".md", ".toml", ".yaml", ".yml", ".json", ".html", ".js", ".py"}:
            files.append(p)
    return files


def _version_checks(findings: list[str]) -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = str(pyproject["project"]["version"])
    init_text = (ROOT / "src" / "askme" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'__version__\s*=\s*"([^"]+)"', init_text)
    if not m or m.group(1) != version:
        findings.append(f"src/askme/__init__.py __version__ ({m.group(1) if m else 'missing'}) != pyproject version ({version})")
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    hm = VERSION_HEADING_RE.search(changelog)
    if not hm or hm.group(1) != version:
        findings.append(f"CHANGELOG.md latest heading ({hm.group(1) if hm else 'missing'}) != version ({version})")
    for readme in ("README.md", "README.zh-CN.md"):
        text = (ROOT / readme).read_text(encoding="utf-8")
        if version not in text:
            findings.append(f"{readme} does not mention current version {version}")
    plugin_yaml = (ROOT / "plugin" / "askme_host" / "plugin.yaml").read_text(encoding="utf-8")
    py_m = re.search(r"^version:\s*([^\s#]+)", plugin_yaml, re.MULTILINE)
    plugin_init = (ROOT / "plugin" / "askme_host" / "__init__.py").read_text(encoding="utf-8")
    pi_m = re.search(r'PLUGIN_VERSION\s*=\s*"([^"]+)"', plugin_init)
    if not py_m or not pi_m or py_m.group(1) != pi_m.group(1):
        findings.append(
            f"plugin version mismatch: plugin.yaml={py_m.group(1) if py_m else 'missing'} "
            f"PLUGIN_VERSION={pi_m.group(1) if pi_m else 'missing'}"
        )
    html = (ROOT / "src" / "askme" / "web" / "workbench.html").read_text(encoding="utf-8")
    assets = set(ASSET_VERSION_RE.findall(html))
    if len(assets) != 1:
        findings.append(f"workbench.html asset versions are inconsistent: {sorted(assets)}")
    # integrations plugin manifests should track the app version when versioned
    for rel in (
        "integrations/claude-code/askme/.claude-plugin/plugin.json",
        "integrations/codex/askme/.codex-plugin/plugin.json",
    ):
        try:
            data = json.loads((ROOT / rel).read_text(encoding="utf-8"))
            if data.get("version") and data["version"] != version:
                findings.append(f"{rel} version ({data['version']}) != {version}")
        except Exception:
            findings.append(f"could not read {rel}")
    # MCP counts
    catalog = json.loads((ROOT / "schemas" / "mcp-tools.v1.json").read_text(encoding="utf-8"))
    total_tools = len(catalog["tools"])
    exposed = sum(1 for t in catalog["tools"].values() if t.get("phase1_exposed"))
    for p in _public_docs() + [ROOT / "README.md", ROOT / "README.zh-CN.md"]:
        text = p.read_text(encoding="utf-8")
        rel = _rel(p)
        for m2 in re.finditer(r"(\d+)\s+(?:个)?对外工具", text):
            if int(m2.group(1)) != exposed:
                findings.append(f"{rel}: exposed tool count {m2.group(1)} != {exposed}")
        for m3 in re.finditer(r"(\d+)\s+(?:个)?exposed\b", text):
            if int(m3.group(1)) != exposed:
                findings.append(f"{rel}: exposed tool count {m3.group(1)} != {exposed}")
        for m4 in re.finditer(r"(\d+)\s+contract tools", text):
            if int(m4.group(1)) != total_tools:
                findings.append(f"{rel}: contract tool count {m4.group(1)} != {total_tools}")
        for m5 in re.finditer(r"(\d+)\s*(?:个)?工具契约", text):
            if int(m5.group(1)) != total_tools:
                findings.append(f"{rel}: contract tool count {m5.group(1)} != {total_tools}")
    # migrations contiguous
    migs = sorted(
        p.name for p in (ROOT / "migrations").glob("[0-9][0-9][0-9][0-9]_*.sql")
    )
    numbers = [int(name[:4]) for name in migs]
    if numbers != list(range(1, len(numbers) + 1)):
        findings.append(f"migrations are not contiguous: {migs}")


def check() -> list[str]:
    findings: list[str] = []
    public_docs = _public_docs()
    tracked = _tracked_files()
    tracked_rel = {_rel(p) for p in tracked}

    # 1. Internal docs must not be tracked.
    internal_tracked = sorted(r for r in tracked_rel if r.startswith("docs/internal/"))
    if internal_tracked:
        findings.append(f"docs/internal is tracked by git: {internal_tracked[:5]}")

    # 2. Index coverage.
    index_files = [p for p in public_docs if p.name == "README.md"]
    indexed: set[str] = set()
    for idx in index_files:
        text = idx.read_text(encoding="utf-8")
        for target in LINK_RE.findall(text):
            resolved = _resolve_link(idx, target)
            try:
                indexed.add(_rel(resolved))
            except ValueError:
                pass
        for token in BACKTICK_RE.findall(text):
            tok = _strip_fragment(token)
            if tok.startswith("docs/"):
                try:
                    indexed.add(_rel((ROOT / tok).resolve()))
                except ValueError:
                    pass
    for p in public_docs:
        rel = _rel(p)
        if p.name == "README.md":
            continue
        if rel not in indexed:
            findings.append(f"{rel}: not indexed from any README.md under docs/")

    # 3. Relative links and backticked paths.
    doc_files = public_docs + [
        ROOT / name for name in ("README.md", "README.zh-CN.md", "CONTRIBUTING.md", "SECURITY.md", "AGENTS.md")
        if (ROOT / name).exists()
    ]
    for p in doc_files:
        rel = _rel(p)
        text = p.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            # Remove inline code before checking Markdown links to avoid false positives.
            no_code = re.sub(r"`[^`]*`", "", line)
            for target in LINK_RE.findall(no_code):
                t = target.strip()
                if not t or t.startswith(("#", "http://", "https://", "mailto:")) or "://" in t:
                    continue
                resolved = _resolve_link(p, t)
                if not resolved.exists():
                    findings.append(f"{rel}:{lineno}: broken link '{target}'")
        for lineno, line in enumerate(text.splitlines(), 1):
            for token in BACKTICK_RE.findall(line):
                tok = token.strip()
                if not tok.startswith(PATH_PREFIXES):
                    continue
                if tok.startswith("docs/internal"):
                    continue
                if not _looks_like_path(tok):
                    continue
                check_tok = tok.split("::", 1)[0] if "::" in tok else tok
                if not _path_exists(check_tok):
                    findings.append(f"{rel}:{lineno}: path does not exist: {tok}")

    # 4. Internal path references in public docs/config/skills.
    scan_files = public_docs + [
        p for p in tracked
        if p.exists() and p.suffix.lower() in {".md", ".toml", ".yaml", ".yml"}
        and not _rel(p).startswith(("docs/internal/", "scratch/"))
    ]
    seen_scan: set[str] = set()
    for p in scan_files:
        rel = _rel(p)
        if rel in seen_scan:
            continue
        seen_scan.add(rel)
        try:
            text = p.read_text(encoding="utf-8")
        except Exception:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if not INTERNAL_REF_RE.search(line):
                continue
            if rel in INTERNAL_ALLOWED_FILES and (
                "gitignored" in line
                or "not tracked" in line
                or "不随仓库分发" in line
                or "git ls-files docs/internal" in line
                or rel in {".gitignore", "scripts/privacy_scan.py", "scripts/docs_check.py"}
            ):
                continue
            findings.append(f"{rel}:{lineno}: references internal path in public content")

    # 5. Naming rules.
    for p in public_docs:
        rel = _rel(p)
        parts = Path(rel).parts
        if parts[-1].startswith("ADR-"):
            if parts[1:-1] != ("adr",) or not re.fullmatch(r"ADR-\d{3}-[a-z0-9-]+\.md", parts[-1]):
                findings.append(f"{rel}: invalid ADR filename")
            continue
        if parts[-1] != "README.md" and not re.fullmatch(r"[a-z0-9][a-z0-9.-]*(?:\.zh-CN)?\.md", parts[-1]):
            findings.append(f"{rel}: filename must be ASCII kebab-case (.zh-CN.md allowed)")
        for part in parts[:-1]:
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", part):
                findings.append(f"{rel}: directory name '{part}' must be lowercase kebab-case")

    # 6. Archive banner (if an archive directory exists).
    archive = DOCS / "archive"
    if archive.is_dir():
        for p in sorted(archive.rglob("*.md")):
            head = p.read_text(encoding="utf-8")[:800]
            if "HISTORICAL" not in head:
                findings.append(f"{_rel(p)}: archive document missing HISTORICAL banner")

    # 7. Versions, tool counts, migrations.
    _version_checks(findings)

    # 8. No hard-coded pytest passed counts in docs.
    for p in public_docs:
        text = p.read_text(encoding="utf-8")
        if PASSED_RE.search(text):
            findings.append(f"{_rel(p)}: contains hard-coded pytest pass count")

    return findings


def main() -> int:
    findings = check()
    if findings:
        print("DOCS CHECK FAILED")
        for f in findings:
            print(" -", f)
        print(f"{len(findings)} finding(s)")
        return 1
    print("docs check OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
