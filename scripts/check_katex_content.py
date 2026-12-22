#!/usr/bin/env python3
"""Extract all $...$ / $$...$$ content from the AskMe database and validate every formula
with real KaTeX (strict mode). Exit 0 only when ERROR and STRICT warnings are both zero.

Use --self-test in CI / clean checkouts without a user database: it seeds a temporary
SQLite database with representative formulas from the shared skill and runs the same
extraction + KaTeX validation path.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

SKIP_TABLES = {"agent_trace_events", "events", "idempotency_keys"}
TEXT_COLUMN_HINTS = ("text", "content", "label", "question", "answer", "summary", "claim", "title", "raw", "purpose", "markdown", "json")

SELF_TEST_ITEMS = [
    "$x^2$ 与 $\\alpha + \\beta = \\gamma$",
    "$\\lim\\limits_{x\\to 0} \\frac{\\sin x}{x} = 1$",
    "$\\prod\\limits_{k=1}^{n} k = n!$",
    "$\\int_0^1 f(x)\\,\\mathrm{d}x$",
    "$\\sum\\limits_{k=0}^{\\infty} \\frac{1}{2^k} = 2$",
    "$\\sqrt[3]{x} + \\binom{n}{k}$",
    "$\\forall x \\in \\mathbb{R},\\; x^2 \\ge 0$",
    "$\\overline{AB} = \\vec{v}$",
    "$\\log\\left(\\frac{1}{x}\\right)$",
    "$\\text{面积} = \\pi r^2$",
    "$$\\begin{aligned} a &= b \\\\ c &= d \\end{aligned}$$",
    "$$\\begin{pmatrix} a & b \\\\ c & d \\end{pmatrix}$$",
    "$$\\begin{cases} x & x \\ge 0 \\\\ -x & x < 0 \\end{cases}$$",
    "价格是 \\$5，不是公式；$\\frac{a}{b} \\cdot \\frac{c}{d}$ 是公式。",
]


def default_db() -> Path:
    home = Path(os.environ.get("ASKME_HOME") or (Path.home() / ".askme"))
    return home / "data" / "askme.db"


def extract(db_path: Path) -> list[dict]:
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    items: list[tuple[str, str]] = []
    seen: set[str] = set()
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    for table in tables:
        if table in SKIP_TABLES:
            continue
        cols = [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]
        for col in cols:
            if not any(h in col.lower() for h in TEXT_COLUMN_HINTS):
                continue
            try:
                rows = con.execute(
                    f'SELECT id, "{col}" AS v FROM "{table}" WHERE "{col}" LIKE ? LIMIT 500',
                    ("%$%",),
                ).fetchall()
            except Exception:
                continue
            for row in rows:
                text = str(row["v"] or "")
                if not text or "$" not in text or text in seen:
                    continue
                seen.add(text)
                items.append((f"{table}:{col}:{row['id']}", text))
    con.close()
    return [{"source": s, "text": t} for s, t in items]


def _run(db: Path, node: str, katex_module: str) -> int:
    items = extract(db)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump(items, fh, ensure_ascii=False)
        tmp = fh.name
    try:
        cmd = [node, str(Path(__file__).with_suffix(".cjs")), tmp]
        if katex_module:
            cmd.append(katex_module)
        return subprocess.call(cmd)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _self_test(node: str, katex_module: str) -> int:
    fd, name = tempfile.mkstemp(suffix=".db", prefix="askme-katex-selftest-")
    os.close(fd)
    db = Path(name)
    try:
        con = sqlite3.connect(db)
        try:
            con.execute("CREATE TABLE sample_items (id INTEGER PRIMARY KEY, text TEXT)")
            con.executemany(
                "INSERT INTO sample_items (id, text) VALUES (?, ?)",
                list(enumerate(SELF_TEST_ITEMS, 1)),
            )
            con.commit()
        finally:
            con.close()
        return _run(db, node, katex_module)
    finally:
        try:
            db.unlink()
        except OSError:
            pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(default_db()))
    ap.add_argument("--self-test", action="store_true", help="run against a temporary seeded database")
    ap.add_argument("--node", default="node")
    ap.add_argument("--katex-module", default=os.environ.get("KATEX_MODULE", ""))
    args = ap.parse_args()
    if args.self_test:
        return _self_test(args.node, args.katex_module)
    db = Path(args.db)
    if not db.exists():
        print(f"database not found: {db}", file=sys.stderr)
        return 2
    return _run(db, args.node, args.katex_module)


if __name__ == "__main__":
    raise SystemExit(main())
