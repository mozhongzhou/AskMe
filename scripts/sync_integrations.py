#!/usr/bin/env python3
"""Keep the Claude Code and Codex integration copies in sync with their sources.

Sources:
- ``skills/askme/`` (shared collaboration skill and KaTeX reference table)
- ``integrations/claude-code/askme/scripts/askme_common.py`` and ``askme_mcp.py``
  (shared stdlib startup helpers; Claude Code package is the source for these two files)

Usage:
  uv run python scripts/sync_integrations.py          # copy source files to both integrations
  uv run python scripts/sync_integrations.py --check  # exit 1 if any copy differs or is missing
"""
from __future__ import annotations

import argparse
import filecmp
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _files_under(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts)


def planned_copies() -> tuple[list[tuple[Path, Path]], list[str]]:
    files: list[tuple[Path, Path]] = []
    errors: list[str] = []
    skill_src = ROOT / "skills" / "askme"
    targets = [
        ROOT / "integrations" / "claude-code" / "askme" / "skills" / "askme",
        ROOT / "integrations" / "codex" / "askme" / "skills" / "askme",
    ]
    for src in _files_under(skill_src):
        rel = src.relative_to(skill_src)
        for dst_root in targets:
            files.append((src, dst_root / rel))
    script_src = ROOT / "integrations" / "claude-code" / "askme" / "scripts"
    script_dst = ROOT / "integrations" / "codex" / "askme" / "scripts"
    for name in ("askme_common.py", "askme_mcp.py"):
        files.append((script_src / name, script_dst / name))
    for src, dst in files:
        if not src.is_file():
            errors.append(f"missing source: {src.relative_to(ROOT).as_posix()}")
    # Detect unexpected extra files in target skill dirs that the source does not define.
    for dst_root in targets:
        expected = {dst for _src, dst in files if dst.is_relative_to(dst_root)}
        for actual in _files_under(dst_root):
            if actual not in expected:
                errors.append(f"unexpected copy without source: {actual.relative_to(ROOT).as_posix()}")
    return files, errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify copies without writing")
    args = parser.parse_args(argv)

    files, errors = planned_copies()
    changed: list[str] = []
    missing: list[str] = []
    for src, dst in files:
        rel = dst.relative_to(ROOT).as_posix()
        if not dst.exists():
            missing.append(rel)
            if not args.check and src.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
            continue
        if not filecmp.cmp(src, dst, shallow=False):
            changed.append(rel)
            if not args.check and src.exists():
                shutil.copyfile(src, dst)

    if args.check:
        findings = errors + [f"missing: {m}" for m in missing] + [f"out of sync: {c}" for c in changed]
        if findings:
            print("INTEGRATION SYNC CHECK FAILED")
            for item in findings:
                print(" -", item)
            print("Run: uv run python scripts/sync_integrations.py")
            return 1
        print(f"integration sync OK ({len(files)} files)")
        return 0

    if errors:
        print("INTEGRATION SYNC FAILED")
        for item in errors:
            print(" -", item)
        return 1
    for rel in changed + missing:
        print("updated", rel)
    print(f"integration sync complete ({len(files)} files, {len(changed) + len(missing)} updated)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
