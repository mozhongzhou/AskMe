"""Migration runner: applies only top-level ``migrations/NNNN_*.sql`` files.

- ignores ``migrations/planned/``
- records checksum in ``schema_migrations``; mismatch is a hard error
- takes a consistent backup before applying a pending migration on a file DB
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from ....errors import MigrationError
from .db import Database

MIGRATION_RE = re.compile(r"^(\d{4})_[A-Za-z0-9_.-]+\.sql$")


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def list_migrations(migrations_dir: Path) -> list[tuple[int, Path]]:
    found: list[tuple[int, Path]] = []
    for path in sorted(migrations_dir.glob("*.sql")):
        m = MIGRATION_RE.match(path.name)
        if not m:
            continue
        found.append((int(m.group(1)), path))
    return sorted(found, key=lambda item: item[0])


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_applied(conn: sqlite3.Connection) -> dict[int, dict]:
    try:
        rows = conn.execute(
            "SELECT version, name, applied_at, checksum FROM schema_migrations"
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {int(r[0]): {"name": r[1], "applied_at": r[2], "checksum": r[3]} for r in rows}


def run_migrations(
    db: Database,
    migrations_dir: str | Path,
    *,
    backups_dir: str | Path | None = None,
) -> list[int]:
    migrations_dir = Path(migrations_dir)
    if not migrations_dir.is_dir():
        raise MigrationError(f"migrations directory not found: {migrations_dir}")
    migrations = list_migrations(migrations_dir)
    if not migrations:
        raise MigrationError(f"no migrations found in {migrations_dir}")

    applied_versions: list[int] = []
    for version, path in migrations:
        sql = path.read_text(encoding="utf-8")
        checksum = _sha256(sql)
        with db._lock:
            applied = _read_applied(db.connection)
            if version in applied:
                if applied[version]["checksum"] != checksum:
                    raise MigrationError(
                        f"checksum mismatch for migration {version}",
                        details={"version": version, "expected": applied[version]["checksum"], "actual": checksum},
                    )
                continue
            # new migration: backup first if file DB
            if not db._is_memory and backups_dir is not None:
                backup_path = Path(backups_dir) / f"pre-migration-{version:04d}-{_utc_stamp()}.db"
                db.backup_to(backup_path)
            try:
                db.connection.executescript("BEGIN IMMEDIATE;\n" + sql + "\nCOMMIT;")
            except Exception as exc:  # noqa: BLE001
                try:
                    db.connection.rollback()
                except sqlite3.Error:
                    pass
                raise MigrationError(
                    f"failed to apply migration {version} ({path.name}): {exc}",
                    details={"version": version, "file": path.name},
                ) from exc
            # record applied row (schema_migrations exists after 0001)
            db.connection.execute("BEGIN IMMEDIATE")
            try:
                db.connection.execute(
                    "INSERT INTO schema_migrations(version, name, applied_at, checksum) VALUES (?,?,?,?)",
                    (version, path.name, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"), checksum),
                )
                db.connection.commit()
            except Exception as exc:  # noqa: BLE001
                db.connection.rollback()
                raise MigrationError(f"failed to record migration {version}: {exc}") from exc
            applied_versions.append(version)
    return applied_versions


def migration_status(db: Database, migrations_dir: str | Path) -> dict:
    migrations_dir = Path(migrations_dir)
    files = list_migrations(migrations_dir)
    with db._lock:
        applied = _read_applied(db.connection)
    return {
        "applied": sorted(applied),
        "pending": [v for v, _ in files if v not in applied],
        "files": len(files),
    }
