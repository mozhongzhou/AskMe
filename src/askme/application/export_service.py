"""Export service: Markdown/JSON, raw-quote confirmation, artifact + event."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from ..i18n import resolve_lang
from ..adapters.export.json import render_json
from ..adapters.export.markdown import render_markdown
from ..adapters.http.security import safe_join
from ..config import Config
from ..domain.events import EventWriter
from ..errors import (
    ConfirmationRequiredError,
    StateTransitionError,
    StaleRevisionError,
    ValidationError,
)
from ..ids import new_id
from ..timeutil import now_iso, utcnow
from .confirmation_service import ConfirmationService, operation_fingerprint
from .recovery import CheckpointWriter
from .tasks_service import TaskService, _json_load, load_task_settings
from .tx import UnitOfWork, request_fingerprint


class ExportService:
    def __init__(self, db: Any, config: Config) -> None:
        self.db = db
        self.config = config
        self.tasks = TaskService(db, config)
        self.confirmations = ConfirmationService(db)

    def _build_data(self, uow: UnitOfWork, task: Mapping[str, Any], *, format: str, preset: str,
                    include_raw_quotes: bool, include_evidence: bool, exported_at: str) -> dict[str, Any]:
        policy = uow.query_one("SELECT * FROM policy_bindings WHERE id=?", (task["policy_binding_id"],))
        cov = uow.query_one("SELECT * FROM task_coverage WHERE task_id=?", (task["id"],))
        coverage = {
            "touched_areas": _json_load(cov["touched_areas_json"], []) if cov else [],
            "open_questions": _json_load(cov["open_questions_json"], []) if cov else [],
        }
        info_nodes = []
        for r in uow.query(
            "SELECT r.activation_state, r.info_node_version_id, n.kind, n.scope, n.sensitivity, n.created_at, "
            "n.updated_at, v.version_no, v.content, v.verification, v.volatility, v.applicable_scope, "
            "v.origin_type, v.content_form, v.source_refs_json "
            "FROM task_info_references r JOIN info_nodes n ON n.id=r.info_node_id "
            "JOIN info_node_versions v ON v.id=r.info_node_version_id WHERE r.task_id=? "
            "ORDER BY r.created_at, r.id", (task["id"],),
        ):
            if preset == "conclusion" and r["activation_state"] != "ACTIVE":
                continue
            info_nodes.append({
                "info_node_id": r["info_node_version_id"], "kind": r["kind"], "scope": r["scope"],
                "sensitivity": r["sensitivity"], "content": r["content"],
                "verification": r["verification"], "volatility": r["volatility"],
                "applicable_scope": r["applicable_scope"], "origin_type": r["origin_type"],
                "content_form": r["content_form"], "source_refs": _json_load(r["source_refs_json"], []),
                "activation_state": r["activation_state"], "version_no": r["version_no"],
            })
        conflicts = []
        for cf in uow.query(
            "SELECT * FROM conflicts WHERE task_id=? AND status IN ('OPEN','EXPLAINED_UNRESOLVED') "
            "ORDER BY created_at, id", (task["id"],),
        ):
            conflicts.append({
                "conflict_id": cf["id"], "conflict_kind": cf["conflict_kind"],
                "description": cf["description"], "conditions": cf["conditions"],
                "status": cf["status"], "node_refs": _json_load(cf["node_refs_json"], []),
            })
        questions = []
        for q in uow.query("SELECT * FROM question_nodes WHERE task_id=? ORDER BY queue_position, id", (task["id"],)):
            questions.append({
                "question_id": q["id"], "text": q["text"], "status": q["status"],
                "why_asked": {"purpose": q["why_purpose"], "wanted_info": q["why_wanted_info"],
                              "helps_with": q["why_helps_with"]},
            })
        answers = []
        raw_quotes = []
        for a in uow.query(
            "SELECT ans.*, ana.feedback_json FROM answers ans "
            "LEFT JOIN analyses ana ON ana.id=ans.latest_analysis_id WHERE ans.task_id=? "
            "ORDER BY ans.answered_at, ans.id", (task["id"],),
        ):
            fb = _json_load(a["feedback_json"], {}) if a["feedback_json"] else {}
            summary = (fb.get("summary") if isinstance(fb, dict) else None) or ""
            item = {
                "answer_id": a["id"], "question_id": a["question_id"], "exit_kind": a["exit_kind"],
                "content_quality": a["content_quality"], "origin_type": a["origin_type"],
                "answered_at": a["answered_at"], "analysis_status": a["analysis_status"],
                "summary": summary,
            }
            if include_raw_quotes:
                item["raw_text"] = a["raw_text"] or ""
                if (a["raw_text"] or "").strip():
                    raw_quotes.append({"answer_id": a["id"], "text": a["raw_text"]})
            answers.append(item)
        events = []
        if preset == "full":
            for ev in uow.query("SELECT * FROM events WHERE task_id=? ORDER BY task_seq", (task["id"],)):
                events.append({
                    "event_id": ev["id"], "task_seq": ev["task_seq"], "event_type": ev["event_type"],
                    "occurred_at": ev["occurred_at"], "aggregate_revision": ev["aggregate_revision"],
                })
        return {
            "export_version": "1.0",
            "exported_at": exported_at,
            "format": format,
            "preset": preset,
            "task_revision": int(task["revision"]),
            "include_raw_quotes": bool(include_raw_quotes),
            "include_evidence": bool(include_evidence),
            "task": {
                "task_id": task["id"], "workspace_id": task["workspace_id"],
                "head_question": task["head_question"], "description": task["description"],
                "task_kind": task["task_kind"], "status": task["status"],
                "main_axis": task["main_axis"], "created_at": task["created_at"],
                "updated_at": task["updated_at"],
            },
            "policy": {
                "policy_id": policy["policy_id"], "policy_version": policy["policy_version"],
                "config_hash": policy["config_hash"],
            },
            "coverage": coverage,
            "info_nodes": info_nodes,
            "conflicts": conflicts,
            "questions": questions,
            "answers": answers,
            "raw_quotes": raw_quotes if include_raw_quotes else [],
            "events": events,
        }

    def export_task(
        self,
        request: Mapping[str, Any],
        *,
        actor: Mapping[str, Any] | None = None,
        panel_direct: bool = False,
    ) -> dict[str, Any]:
        tool_name = "askme_export_task"
        idem_key = request["idempotency_key"]
        fingerprint = request_fingerprint(tool_name, request)
        actor = dict(actor or {})
        actor_type = actor.get("actor_type", "HOST_AGENT")
        actor_id = actor.get("actor_id")
        source_channel = actor.get("source_channel", "mcp")
        workspace_id = request["workspace_id"]
        task_id = request["task_id"]
        fmt = request["format"]
        preset = request["preset"]
        include_raw = bool(request.get("include_raw_quotes", self.config.get("export.include_raw_quotes_default")))
        include_evidence = bool(request.get("include_evidence", self.config.get("export.include_evidence_default")))
        lang = resolve_lang(request.get("lang"))
        expected = int(request["expected_revision"])
        if fmt not in ("markdown", "json"):
            raise ValidationError("Phase 1 export supports markdown/json only")
        if preset not in ("conclusion", "full"):
            raise ValidationError("Phase 1 export supports conclusion/full presets only")

        uow = UnitOfWork(self.db)
        with uow.transaction():
            cached = uow.get_idempotent(tool_name, idem_key, fingerprint)
            if cached is not None:
                return cached
            task = self.tasks._require_task_in_workspace(uow, workspace_id, task_id)
            if int(task["revision"]) != expected:
                raise StaleRevisionError(expected, int(task["revision"]))
            confirmation_basis = "AUTO_POLICY"
            if include_raw:
                fp = operation_fingerprint({
                    "purpose": "EXPORT_RAW_QUOTES", "task_id": task_id, "format": fmt,
                    "preset": preset, "include_raw_quotes": True, "task_revision": int(task["revision"]),
                })
                session = actor if (panel_direct and actor_type == "PANEL_USER") else None
                basis = self.confirmations.consume_in_tx(
                    uow, challenge_id=request.get("confirmation_challenge_id"),
                    purpose="EXPORT_RAW_QUOTES", target_type="task", target_id=task_id,
                    operation_fingerprint=fp, actor_type=actor_type, session=session,
                )
                confirmation_basis = basis["confirmation_basis"]
            now = now_iso()
            data = self._build_data(
                uow, task, format=fmt, preset=preset, include_raw_quotes=include_raw,
                include_evidence=include_evidence, exported_at=now,
            )
            text = render_markdown(data, lang=lang) if fmt == "markdown" else render_json(data)
            content = text.encode("utf-8")
            sha = hashlib.sha256(content).hexdigest()
            exp_id = new_id("exp")
            ts = utcnow().strftime("%Y%m%dT%H%M%SZ")
            ext = "md" if fmt == "markdown" else "json"
            file_name = f"askme-{task_id}-r{int(task['revision'])}-{ts}-{exp_id}.{ext}"
            self.config.exports_dir.mkdir(parents=True, exist_ok=True)
            path = safe_join(self.config.exports_dir, file_name)
            path.write_bytes(content)
            rel_path = f"exports/{file_name}"
            uow.execute(
                "INSERT INTO export_artifacts(id, task_id, format, preset, scope_json, include_raw_quotes, "
                "task_revision, event_seq_start, event_seq_end, file_name, rel_path, size_bytes, sha256, "
                "created_at, created_by_actor_type, created_by_actor_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    exp_id, task_id, fmt, preset, "{}", 1 if include_raw else 0, int(task["revision"]),
                    None, int(task["last_event_seq"]), file_name, rel_path, len(content), sha, now,
                    actor_type, actor_id,
                ),
            )
            payload = {
                "export_artifact_id": exp_id, "format": fmt, "preset": preset,
                "include_raw_quotes": include_raw, "task_revision": int(task["revision"]),
            }
            if include_raw:
                payload["confirmation_basis"] = confirmation_basis
            writer = EventWriter(uow)
            writer.append(
                event_type="ExportCreated", workspace_id=workspace_id, task_id=task_id,
                payload=payload, actor_type=actor_type, actor_id=actor_id,
                source_channel=source_channel, aggregate_revision=int(task["revision"]), occurred_at=now,
            )
            CheckpointWriter(uow).write(task_id, trigger="MANUAL")
            result = {
                "artifact": {
                    "export_artifact_id": exp_id, "format": fmt, "preset": preset,
                    "include_raw_quotes": include_raw, "task_revision": int(task["revision"]),
                    "file_name": file_name, "download_path": f"/api/v1/panel/exports/{exp_id}/download",
                    "size_bytes": len(content), "sha256": sha,
                }
            }
            uow.put_idempotent(tool_name, idem_key, fingerprint, result, workspace_id=workspace_id, task_id=task_id)
        return result
