"""AskMe command line interface."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .adapters.persistence.sqlite.db import Database
from .adapters.persistence.sqlite.migrations import run_migrations
from .application.auth_service import AuthService
from .application.context_assembler import ContextAssembler
from .application.lifecycle import (
    acquire_lock,
    daemon_status,
    ensure_daemon,
    release_lock,
    stop_daemon,
)
from .application.recovery import doctor_verify
from .application.tx import UnitOfWork
from .config import Config, load_config
from .errors import AskMeError


def _cfg(args: argparse.Namespace) -> Config:
    env = dict(os.environ)
    if getattr(args, "home", None):
        env["ASKME_HOME"] = args.home
    return load_config(getattr(args, "config", None), env=env)


def _print(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def cmd_init(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    try:
        applied = run_migrations(db, cfg.migrations_dir, backups_dir=cfg.backups_dir)
    finally:
        db.close()
    auth = AuthService(db if False else None, cfg.runtime_dir)  # tokens only need runtime dir
    tokens = auth.ensure_tokens()
    _print({
        "ok": True,
        "data_dir": str(cfg.data_dir),
        "db_path": str(cfg.db_path),
        "config_path": str(cfg.config_path) if cfg.config_path else None,
        "migrations_applied": applied,
        "tokens_ready": sorted(tokens.keys()),
    })
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    cfg.ensure_dirs()
    try:
        import json as _json
        import sys as _sys
        from .config import PROJECT_ROOT as _PROJECT_ROOT
        (cfg.runtime_dir / "install.json").write_text(
            _json.dumps({
                "project_root": str(_PROJECT_ROOT),
                "python": _sys.executable,
                "python_args": ["-m", "askme.cli", "mcp-stdio"],
                "askme_home": str(cfg.data_dir),
                "port": int(cfg.port),
                "base_url": f"http://127.0.0.1:{int(cfg.port)}",
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass
    acquire_lock(cfg)
    try:
        db = Database(cfg.db_path)
        run_migrations(db, cfg.migrations_dir, backups_dir=cfg.backups_dir)
        db.close()
        AuthService(None, cfg.runtime_dir).ensure_tokens()
        from .adapters.http.app import create_app
        import uvicorn
        app = create_app(cfg)
        config = uvicorn.Config(
            app, host=cfg.host, port=cfg.port, log_level="info", access_log=False,
            timeout_graceful_shutdown=5,
        )
        server = uvicorn.Server(config)
        app.state.request_shutdown = lambda: setattr(server, "should_exit", True)
        try:
            server.run()
        finally:
            try:
                app.state.db.wal_checkpoint_truncate()
            except Exception:
                pass
            try:
                app.state.db.close()
            except Exception:
                pass
    finally:
        release_lock(cfg)
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    stopped = stop_daemon(cfg)
    _print({"ok": True, "stopped": stopped})
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    status = daemon_status(cfg)
    _print(status)
    return 0 if status["running"] else 1


def cmd_pair(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    try:
        run_migrations(db, cfg.migrations_dir, backups_dir=cfg.backups_dir)
        auth = AuthService(db, cfg.runtime_dir)
        result = auth.create_pairing_code(ttl_seconds=args.ttl)
    finally:
        db.close()
    _print({
        "pairing_code": result["code"],
        "expires_at": result["expires_at"],
        "panel_url": cfg.api_base_url() + "/",
    })
    return 0


def cmd_auth(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    if args.auth_command == "revoke":
        db = Database(cfg.db_path)
        try:
            auth = AuthService(db, cfg.runtime_dir)
            count = auth.revoke_all_sessions()
        finally:
            db.close()
        _print({"ok": True, "revoked_sessions": count})
        return 0
    return 2


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    db = Database(cfg.db_path)
    try:
        run_migrations(db, cfg.migrations_dir, backups_dir=cfg.backups_dir)
        report = doctor_verify(UnitOfWork(db))
    finally:
        db.close()
    _print(report)
    return 0 if report["ok"] else 1


def _find_task(db: Database, task_id: str):
    uow = UnitOfWork(db)
    row = uow.query_one("SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,))
    if row is None:
        from .errors import TaskNotFoundError
        raise TaskNotFoundError(f"task not found: {task_id}")
    return row


def cmd_context(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    db = Database(cfg.db_path)
    try:
        run_migrations(db, cfg.migrations_dir, backups_dir=cfg.backups_dir)
        if args.context_command == "show":
            row = _find_task(db, args.task_id)
            ctx = ContextAssembler(db, cfg)
            packet = ctx.build(
                workspace_id=row["workspace_id"], task_id=args.task_id,
                purpose=args.purpose, question_id=args.question_id,
            )
            _print(packet)
            return 0
    finally:
        db.close()
    return 2


def cmd_export(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    db = Database(cfg.db_path)
    try:
        run_migrations(db, cfg.migrations_dir, backups_dir=cfg.backups_dir)
        row = _find_task(db, args.task_id)
        from .application.export_service import ExportService
        svc = ExportService(db, cfg)
        result = svc.export_task({
            "idempotency_key": args.idempotency_key or f"cli-export-{__import__('uuid').uuid4().hex[:16]}",
            "expected_revision": args.expected_revision if args.expected_revision is not None else int(row["revision"]),
            "workspace_id": row["workspace_id"], "task_id": args.task_id,
            "format": args.format, "preset": args.preset,
            "include_raw_quotes": bool(args.include_raw_quotes),
            "include_evidence": True,
            "lang": args.lang,
            **({"confirmation_challenge_id": args.challenge_id} if args.challenge_id else {}),
        }, actor={"actor_type": "CLI_USER", "source_channel": "cli", "actor_id": "cli"},
            panel_direct=False)
        _print(result)
        return 0
    finally:
        db.close()


def cmd_mcp_stdio(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    from .adapters.mcp.server import run_mcp_stdio
    return run_mcp_stdio(cfg)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="askme", description="AskMe CLI")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--config", help="path to config.toml")
    parser.add_argument("--home", help="override ASKME_HOME/data dir")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="initialize data dir, DB and runtime tokens")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("serve", help="run local daemon (foreground)")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("stop", help="stop daemon")
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("status", help="show daemon status")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("pair", help="create a one-time Panel pairing code")
    p.add_argument("--ttl", type=int, default=300)
    p.set_defaults(func=cmd_pair)

    p = sub.add_parser("auth", help="auth administration")
    auth_sub = p.add_subparsers(dest="auth_command", required=True)
    r = auth_sub.add_parser("revoke", help="revoke all Panel sessions")
    r.set_defaults(func=cmd_auth)

    p = sub.add_parser("doctor", help="verify projection/event/checkpoint consistency")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("context", help="context operations")
    ctx_sub = p.add_subparsers(dest="context_command", required=True)
    show = ctx_sub.add_parser("show", help="print Context Packet JSON")
    show.add_argument("task_id")
    show.add_argument("--purpose", default="turn")
    show.add_argument("--question-id", default=None)
    show.set_defaults(func=cmd_context)

    p = sub.add_parser("export", help="export a task")
    p.add_argument("task_id")
    p.add_argument("--format", choices=["markdown", "json"], default="markdown")
    p.add_argument("--preset", choices=["conclusion", "full"], default="conclusion")
    p.add_argument("--include-raw-quotes", action="store_true")
    p.add_argument("--lang", choices=["zh-CN", "en"], default="zh-CN", help="language for generated Markdown headings")
    p.add_argument("--challenge-id", default=None)
    p.add_argument("--expected-revision", type=int, default=None)
    p.add_argument("--idempotency-key", default=None)
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("mcp-stdio", help="run MCP stdio bridge (20 AskMe tools)")
    p.set_defaults(func=cmd_mcp_stdio)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except AskMeError as exc:
        print(json.dumps({"error": exc.to_dict()}, ensure_ascii=False), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
