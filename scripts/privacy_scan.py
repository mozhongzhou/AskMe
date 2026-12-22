#!/usr/bin/env python3
"""Pre-release privacy scan for the AskMe public repository.

By default scans every non-ignored file in the workspace (git-tracked files plus
untracked files not excluded by .gitignore) for:
- machine-specific home paths
- optional local privacy words (.privacy-words.local, gitignored)
- likely credential strings
- forbidden data files (databases, .env, auth files, runtime folders)

Use --tracked to restrict the scan to git-tracked files (e.g. when checking a
clean checkout only). Exit code 1 when findings exist.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {
    ".git", ".venv", ".pytest_cache", ".ruff_cache", ".mypy_cache",
    "__pycache__", "node_modules", "dist", "build", ".askme", "runtime", "scratch",
}
FORBIDDEN_NAMES = {".env", "auth.json", "shared_nous_auth.json", ".privacy-words.local"}
FORBIDDEN_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".pem", ".key", ".p12"}
ALLOWED_PLACEHOLDER = r"(?:<[^>]+>|you|user|example|username|me)"
PATH_PATTERNS = [
    re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+(?!" + ALLOWED_PLACEHOLDER + r"\b)[A-Za-z0-9._-]+", re.I),
    re.compile(r"/c/Users/(?!" + ALLOWED_PLACEHOLDER + r"\b)[A-Za-z0-9._-]+", re.I),
]
SECRET_PATTERNS = [
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"(?i)(?:api[_-]?key|secret|password)\s*[:=]\s*['\"][A-Za-z0-9_\-./+]{20,}['\"]"),
]
TEXT_SUFFIXES = {".md", ".txt", ".py", ".js", ".mjs", ".css", ".html", ".json", ".toml", ".yaml", ".yml", ".sql", ".example", ".cfg", ".ini", ".sh", ".ps1", ".bat", ".cmd", ".ts", ".tsx"}


def _existing(paths: list[Path]) -> list[Path]:
    seen: set[Path] = set()
    out: list[Path] = []
    for p in paths:
        if p in seen or not p.is_file():
            continue
        seen.add(p)
        out.append(p)
    return out


def tracked_files(root: Path, *, include_untracked: bool = False) -> list[Path]:
    """Return git-tracked files, plus untracked non-ignored files when requested.

    Deleted-but-tracked paths are skipped so the count reflects files on disk.
    Falls back to walking the workspace when git is unavailable.
    """
    try:
        cmd = ["git", "-C", str(root), "ls-files", "-z"]
        if include_untracked:
            cmd += ["--cached", "--others", "--exclude-standard"]
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL)
        files = [root / p for p in out.decode("utf-8", "replace").split("\0") if p]
        files = _existing(files)
        if files:
            return files
    except Exception:
        pass
    return all_files(root)


def workspace_files(root: Path) -> list[Path]:
    """All non-ignored files in the workspace: tracked union untracked non-ignored."""
    return tracked_files(root, include_untracked=True)


def all_files(root: Path) -> list[Path]:
    files = []
    internal_prefixes = ("docs/internal",)
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        dirnames[:] = [
            d for d in dirnames
            if d not in SKIP_DIRS
            and (not d.startswith(".") or d == ".github")
            and not any((rel_dir == "docs" and d == pref.split("/")[1]) or (rel_dir + "/" + d).startswith(pref) for pref in internal_prefixes)
        ]
        for fn in filenames:
            if fn == ".privacy-words.local":
                continue
            p = Path(dirpath) / fn
            if p.is_file():
                files.append(p)
    return files


def load_private_words(root: Path) -> list[str]:
    words = []
    env_words = os.environ.get("ASKME_PRIVACY_WORDS", "")
    if env_words:
        words.extend([w.strip() for w in env_words.split(",") if w.strip()])
    wl = root / ".privacy-words.local"
    if wl.exists():
        for line in wl.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                words.append(line)
    return sorted(set(words), key=len, reverse=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--tracked",
        action="store_true",
        help="scan only git-tracked files (default: tracked plus untracked non-ignored workspace files)",
    )
    parser.add_argument(
        "--all-files",
        action="store_true",
        help="deprecated alias; the default already scans all non-ignored workspace files",
    )
    parser.add_argument("--root", default=str(ROOT))
    args = parser.parse_args()
    root = Path(args.root).resolve()
    files = tracked_files(root) if args.tracked else workspace_files(root)
    words = load_private_words(root)
    private_res = [re.compile(r"(?i)(?<![A-Za-z0-9_])" + re.escape(w) + r"(?![A-Za-z0-9_])") for w in words]
    findings: list[str] = []
    for p in files:
        rel = p.relative_to(root).as_posix()
        if p.name in FORBIDDEN_NAMES or p.suffix.lower() in FORBIDDEN_SUFFIXES:
            findings.append(f"{rel}: forbidden data/auth file")
            continue
        if rel.startswith(("docs/internal/", "runtime/", "scratch/")):
            findings.append(f"{rel}: internal/development artifact should not be published")
            continue
        try:
            if p.stat().st_size > 2_000_000:
                continue
            if p.suffix.lower() not in TEXT_SUFFIXES and p.name not in {"Dockerfile", "Makefile"}:
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for rx in PATH_PATTERNS:
                if rx.search(line):
                    findings.append(f"{rel}:{lineno}: local user path")
                    break
            for rx in SECRET_PATTERNS:
                if rx.search(line):
                    findings.append(f"{rel}:{lineno}: possible credential")
                    break
            for rx in private_res:
                if rx.search(line):
                    findings.append(f"{rel}:{lineno}: local privacy word")
                    break
    # dedupe, keep order
    seen = set(); ordered = []
    for f in findings:
        if f not in seen:
            seen.add(f); ordered.append(f)
    if ordered:
        print("PRIVACY SCAN FAILED")
        for f in ordered[:200]:
            print(" -", f)
        print(f"{len(ordered)} finding(s)")
        return 1
    print(f"privacy scan OK ({len(files)} files, {len(words)} private word(s))")
    return 0


if __name__ == "__main__":
    sys.exit(main())
