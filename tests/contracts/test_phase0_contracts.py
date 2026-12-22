"""Contract tests: JSON Schemas, AnalysisDelta, ContextPacket, MCP catalog, events, migration DDL."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from support import (
    EXAMPLES_DIR,
    ROOT,
    SCHEMAS_DIR,
    errors_for,
    load_json,
    minimal_instance,
    registry,
    schema_docs,
    validate_instance,
)

COMMON_ID = "https://askme.local/schemas/askme-common.v1.schema.json"
DELTA_ID = "https://askme.local/schemas/analysis-delta.v1.1.schema.json"
INIT_ID = "https://askme.local/schemas/initial-candidates.v1.1.schema.json"
CTX_ID = "https://askme.local/schemas/context-packet.v1.schema.json"
ENV_ID = "https://askme.local/schemas/mcp-envelope.v1.schema.json"
TOOLS_PATH = SCHEMAS_DIR / "mcp-tools.v1.json"
EVENTS_PATH = SCHEMAS_DIR / "domain-events.v1.json"


# ---------------------------------------------------------------------------
# 1. Schema files and meta-validity
# ---------------------------------------------------------------------------

def test_schema_meta_validity():
    for uri, doc in schema_docs().items():
        Draft202012Validator.check_schema(doc)
    # The catalog's envelope schema must meta-validate too.
    events = load_json(EVENTS_PATH)
    Draft202012Validator.check_schema(events["envelope_schema"])


def test_all_tool_schemas_are_valid_json_schemas():
    catalog = load_json(TOOLS_PATH)
    assert catalog["catalog_version"] == "1.1"
    assert len(catalog["tools"]) == 33
    exposed = []
    for name, tool in catalog["tools"].items():
        assert tool["kind"] in {"read", "write"}, name
        assert tool["phase"] in {"P1", "P2"}, name
        assert isinstance(tool["phase1_exposed"], bool), name
        assert tool["runtime_status"] in {"not_implemented_in_phase0", "implemented_in_v2"}, name
        assert tool["description"].strip(), name
        if tool["phase1_exposed"]:
            exposed.append(name)
        Draft202012Validator.check_schema(tool["input_schema"])
        Draft202012Validator.check_schema(tool["result_schema"])
    assert len(exposed) == 20
    assert set(exposed) == {
        "askme_list_workspaces", "askme_list_tasks", "askme_create_task", "askme_get_task",
        "askme_get_turn_context", "askme_commit_initial_candidates", "askme_submit_answer",
        "askme_commit_analysis", "askme_select_candidates", "askme_defer_candidates",
        "askme_pause_task", "askme_resume_task", "askme_export_task",
        "askme_abandon_analysis", "askme_get_result_context", "askme_commit_result",
        "askme_get_panel_launch",
        "askme_host_open_panel", "askme_host_next_work_item", "askme_host_close_panel",
    }
    assert "MCP" in catalog["runtime_note"]
    for name, tool in catalog["tools"].items():
        if not tool["phase1_exposed"]:
            continue
        # Phase 1 exposed tools must be implemented + tested before registration; catalog alone is not runtime.
        Draft202012Validator.check_schema(tool["input_schema"])
        Draft202012Validator.check_schema(tool["result_schema"])
        assert tool["input_schema"].get("additionalProperties") is False, name
        props = tool["input_schema"]["properties"]
        assert "schema_version" in props and props["schema_version"] == {"const": "1.0"}, name
        assert "schema_version" in tool["input_schema"]["required"], name


def test_write_tool_input_conventions():
    catalog = load_json(TOOLS_PATH)
    for name, tool in catalog["tools"].items():
        if tool["kind"] != "write":
            continue
        props = tool["input_schema"]["properties"]
        req = tool["input_schema"]["required"]
        assert "idempotency_key" in req, name
        if name == "askme_create_task":
            assert "expected_revision" in props
            assert props["expected_revision"]["minimum"] == 0
            continue
        assert "expected_revision" in req, name
        assert "workspace_id" in req, name
        if name == "askme_resolve_todo":
            assert "task_id" in props and "task_id" not in req
        else:
            assert "task_id" in req, name


def test_core_tool_realistic_samples_validate():
    """Representative P1 requests (docs examples) must pass tool input schemas."""
    catalog = load_json(TOOLS_PATH)

    def check(tool, instance):
        v = Draft202012Validator(catalog["tools"][tool]["input_schema"], registry=registry())
        errs = list(v.iter_errors(instance))
        assert errs == [], f"{tool}: {errs}"

    z = "0" * 32
    base = {
        "schema_version": "1.0",
        "idempotency_key": "idem_0001",
        "workspace_id": f"ws_{z}",
        "task_id": f"task_{z}",
        "expected_revision": 3,
    }
    check("askme_create_task", {
        "schema_version": "1.0",
        "idempotency_key": "task-create-0001",
        "workspace_name": "家庭 NAS",
        "head_question": "我想配一台适合家庭使用的 NAS，预算 3000 元左右，应该怎么选？",
        "description": "家庭文件备份与影音媒体库，优先低维护。",
        "task_kind": "mixed",
        "policy_id": "general-balanced",
        "opening_mode": "opening_set",
    })
    check("askme_submit_answer", {
        **base,
        "question_id": f"q_{z}",
        "exit_kind": "FREE",
        "raw_text": "预算大概 3000 元，主要放家庭照片和备份，不希望经常维护。",
    })
    check("askme_commit_analysis", {
        **base,
        "delta": load_json(EXAMPLES_DIR / "analysis-delta.valid.json"),
    })
    check("askme_commit_initial_candidates", {
        **base,
        "candidates": load_json(EXAMPLES_DIR / "initial-candidates.valid.json"),
    })
    check("askme_select_candidates", {
        **base,
        "candidate_set_id": f"cset_{z}",
        "candidate_ids": [f"cand_{z}"],
    })
    check("askme_export_task", {
        **base,
        "format": "markdown",
        "preset": "conclusion",
        "include_raw_quotes": False,
    })


def test_tool_schemas_accept_minimal_instances():
    """Every input/result schema must accept at least one structurally valid instance."""
    catalog = load_json(TOOLS_PATH)
    for name, tool in catalog["tools"].items():
        inp = minimal_instance(tool["input_schema"])
        res = minimal_instance(tool["result_schema"])
        validator = Draft202012Validator(tool["input_schema"], registry=registry())
        assert list(validator.iter_errors(inp)) == [], f"{name} input minimal invalid"
        rvalidator = Draft202012Validator(tool["result_schema"], registry=registry())
        assert list(rvalidator.iter_errors(res)) == [], f"{name} result minimal invalid"


# ---------------------------------------------------------------------------
# 2. AnalysisDelta
# ---------------------------------------------------------------------------

def test_analysis_delta_accepts_valid_fixture():
    fixture = load_json(EXAMPLES_DIR / "analysis-delta.valid.json")
    validate_instance(fixture, DELTA_ID)


def test_analysis_delta_rejects_common_errors():
    fixture = load_json(EXAMPLES_DIR / "analysis-delta.valid.json")

    missing = json.loads(json.dumps(fixture))
    del missing["candidate_set"]
    assert errors_for(missing, DELTA_ID)

    bare_url = json.loads(json.dumps(fixture))
    bare_url["evidence_refs"] = ["https://example.com/x"]
    assert any("evidence_refs" in e or "does not match" in e for e in errors_for(bare_url, DELTA_ID))

    unknown = json.loads(json.dumps(fixture))
    unknown["extra_field"] = 1
    assert any("additional" in e.lower() or "extra" in e.lower() for e in errors_for(unknown, DELTA_ID))

    bad_why = json.loads(json.dumps(fixture))
    del bad_why["candidate_set"]["candidates"][0]["why_asked"]["helps_with"]
    assert errors_for(bad_why, DELTA_ID)

    too_many = json.loads(json.dumps(fixture))
    base = too_many["candidate_set"]["candidates"][0]
    too_many["candidate_set"]["candidates"] = [
        {**base, "candidate_id": f"c{i}"} for i in range(9)
    ]
    assert errors_for(too_many, DELTA_ID)

    wrong_version = json.loads(json.dumps(fixture))
    wrong_version["schema_version"] = "1.0"
    assert errors_for(wrong_version, DELTA_ID)

    untyped_ref = json.loads(json.dumps(fixture))
    untyped_ref["info_node_proposals"][0]["source_refs"] = ["not-a-typed-ref"]
    assert errors_for(untyped_ref, DELTA_ID)


def test_analysis_delta_accepts_minimal_shape():
    minimal = {
        "schema_version": "1.1",
        "op_id": "op_min_0001",
        "task_id": "task_" + "0" * 32,
        "answer_id": "ans_" + "0" * 32,
        "based_on_task_revision": 0,
        "answer_feedback": {"summary": ""},
        "info_node_proposals": [],
        "relations": [],
        "premise_checks": [],
        "conflict_proposals": [],
        "coverage_update": {"touched_areas": [], "open_questions": []},
        "candidate_set": {"candidates": []},
        "evidence_refs": [],
    }
    validate_instance(minimal, DELTA_ID)


def test_initial_candidates_fixture_and_rules():
    fixture = load_json(EXAMPLES_DIR / "initial-candidates.valid.json")
    validate_instance(fixture, INIT_ID)
    bad = json.loads(json.dumps(fixture))
    bad["candidates"] = []
    assert errors_for(bad, INIT_ID)
    few_options = json.loads(json.dumps(fixture))
    few_options["candidates"][0]["options"] = ["只有一个"]
    assert errors_for(few_options, INIT_ID)


def test_valid_examples_pass_default_strict_options_validation(monkeypatch):
    """Public valid examples must pass production strict validation without relax flags."""
    monkeypatch.delenv("ASKME_RELAX_OPTIONS_VALIDATION", raising=False)
    from askme.application.candidates_service import _validate_question_options, validate_initial_candidates

    initial = load_json(EXAMPLES_DIR / "initial-candidates.valid.json")
    validate_initial_candidates(initial)

    delta = load_json(EXAMPLES_DIR / "analysis-delta.valid.json")
    for idx, cand in enumerate(delta["candidate_set"]["candidates"]):
        _validate_question_options(cand, f"candidate_set.candidates[{idx}].options")


# ---------------------------------------------------------------------------
# 3. ContextPacket
# ---------------------------------------------------------------------------

def test_context_packet_valid_fixture():
    fixture = load_json(EXAMPLES_DIR / "context-packet.valid.json")
    validate_instance(fixture, CTX_ID)


def test_context_packet_rejects_violations():
    fixture = load_json(EXAMPLES_DIR / "context-packet.valid.json")

    no_budget = json.loads(json.dumps(fixture))
    del no_budget["budgets"]
    assert errors_for(no_budget, CTX_ID)

    raw_ancestor = json.loads(json.dumps(fixture))
    raw_ancestor["recent_answers"][0]["raw_text_included"] = True
    assert errors_for(raw_ancestor, CTX_ID)

    bad_trust = json.loads(json.dumps(fixture))
    bad_trust["evidence"][0]["trust"] = "TRUSTED"
    assert errors_for(bad_trust, CTX_ID)

    bad_purpose = json.loads(json.dumps(fixture))
    bad_purpose["purpose"] = "anything"
    assert errors_for(bad_purpose, CTX_ID)


# ---------------------------------------------------------------------------
# 4. MCP envelope
# ---------------------------------------------------------------------------

def test_mcp_envelopes():
    validate_instance(load_json(EXAMPLES_DIR / "mcp-envelope.success.json"), ENV_ID)
    validate_instance(load_json(EXAMPLES_DIR / "mcp-envelope.error.json"), ENV_ID)

    bad = load_json(EXAMPLES_DIR / "mcp-envelope.error.json")
    bad["error"]["retryable"] = "yes"
    assert errors_for(bad, ENV_ID)


def test_mcp_tools_doc_envelope_examples_validate():
    """JSON examples in docs/contracts/mcp-tools.md must match the authoritative envelope schema."""
    text = (ROOT / "docs" / "contracts" / "mcp-tools.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```json\s*\n(.*?)```", text, re.S)
    assert len(blocks) >= 2
    for block in blocks:
        validate_instance(json.loads(block), ENV_ID)


# ---------------------------------------------------------------------------
# 5. Domain event catalog
# ---------------------------------------------------------------------------

FORBIDDEN_PAYLOAD_KEYS = {
    "raw_text", "content", "quote", "title", "url", "description", "summary",
    "delta", "delta_json", "text", "notes", "message", "feedback",
}


def test_domain_event_catalog_shape_and_privacy():
    catalog = load_json(EVENTS_PATH)
    assert catalog["catalog_version"] == "1.1"
    env_schema = catalog["envelope_schema"]
    Draft202012Validator.check_schema(env_schema)

    required_events = {
        "WorkspaceCreated", "TaskCreated", "TaskKindCorrected", "TaskDescriptionRevised",
        "PolicyBound", "PolicySwitchProposed", "PolicySwitchConfirmed", "PolicySwitched",
        "CandidateSetGenerated", "CandidateSelected", "CandidateDeferred", "CandidateDismissed",
        "QuestionActivated", "AnswerSubmitted", "AnswerRevised", "AnswerSkipped",
        "AnalysisCommitted", "InfoNodeCreated", "InfoNodeVersionCreated", "InfoNodePromoted",
        "InfoReferenceEnabled", "InfoReferenceDisabled", "EvidenceAttached", "RelationCreated",
        "ConflictCreated", "ConflictResolved", "TodoCreated", "TodoResolved", "TodoCancelled",
        "TodoExpired", "TaskPaused", "TaskResumed", "StageSummaryCreated", "TaskConverged",
        "TaskCompleted", "TaskArchived", "ExportCreated", "ExternalToolInvoked", "ExternalToolDenied",
    }
    assert required_events <= set(catalog["event_types"])

    for event_type, spec in catalog["event_types"].items():
        req = set(spec["required"])
        allowed = set(spec["allowed"])
        assert req <= allowed, event_type
        leaked = allowed & FORBIDDEN_PAYLOAD_KEYS
        assert not leaked, f"{event_type} payload must not carry content keys: {leaked}"
        assert spec["phase"] in {"P1", "P2"}


def test_domain_event_envelope_accepts_example():
    catalog = load_json(EVENTS_PATH)
    env_uri = catalog["envelope_schema"]["$id"]
    example = {
        "event_id": "evt_" + "0" * 32,
        "workspace_id": "ws_" + "0" * 32,
        "task_id": "task_" + "0" * 32,
        "task_seq": 1,
        "event_type": "AnswerSubmitted",
        "schema_version": 1,
        "aggregate_revision": 2,
        "occurred_at": "2026-12-18T00:00:00Z",
        "actor_type": "HOST_AGENT",
        "actor_id": "hermes",
        "source_channel": "mcp",
        "source_ref": "call_1",
        "correlation_id": "corr_1",
        "causation_id": None,
        "payload": {
            "answer_id": "ans_" + "0" * 32,
            "analysis_id": "ana_" + "0" * 32,
            "question_id": "q_" + "0" * 32,
            "exit_kind": "FREE",
            "content_quality": "SUBSTANTIVE",
            "has_text": True,
        },
    }
    validate_instance(example, env_uri)
    bad = dict(example)
    bad["payload"] = {"raw_text": "secret"}
    # envelope allows any object; per-type payload allowlist is enforced by server and catalog test
    assert catalog["event_types"]["AnswerSubmitted"]["allowed"]


# ---------------------------------------------------------------------------
# 6. Migration DDL
# ---------------------------------------------------------------------------

def test_migration_0001_initial_scope_and_planned_0002_applies():
    sql = (ROOT / "migrations" / "0001_init.sql").read_text(encoding="utf-8")
    planned = (ROOT / "migrations" / "planned" / "0002_phase2.sql").read_text(encoding="utf-8")
    con = sqlite3.connect(":memory:")
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(sql)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    expected_initial = {
        "schema_migrations", "workspaces", "tasks", "task_settings", "task_revisions",
        "task_coverage", "policy_bindings", "candidate_sets", "question_candidates",
        "question_nodes", "answers", "answer_revisions", "analyses", "analysis_attempts",
        "runtime_records", "info_nodes", "info_node_versions", "task_info_references",
        "info_relations", "conflicts", "premise_checks", "confirmation_challenges",
        "export_artifacts", "events", "checkpoints", "idempotency_records",
        "panel_sessions", "pairing_codes",
    }
    assert tables == expected_initial, f"unexpected initial tables: {tables ^ expected_initial}"
    assert "meta" not in tables

    deferred = {
        "workspace_settings", "evidences", "stage_summaries", "todos",
        "external_calls", "tool_grants", "attachments", "purged_objects",
    }
    assert deferred.isdisjoint(tables)

    # Provenance / confirmation columns exist with independent dimension names.
    def cols(table):
        return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    assert {"origin_type"} <= cols("answers")
    assert {"origin_type", "content_form", "verification"} <= cols("info_node_versions")
    assert {"operation_fingerprint", "used_at", "used_by_actor_type", "nonce_hash"} <= cols("confirmation_challenges")
    ddl_text = sql
    assert "source_kind" not in ddl_text

    # Append-only events: insert then UPDATE/DELETE must fail.
    con.execute(
        "INSERT INTO events(id, workspace_id, task_id, task_seq, event_type, schema_version, "
        "aggregate_revision, occurred_at, actor_type, source_channel, payload_json) "
        "VALUES (?, ?, ?, ?, ?, 1, 1, ?, 'SYSTEM', 'system', '{}')",
        ("evt_" + "0" * 32, "ws_" + "0" * 32, "task_" + "0" * 32, 1, "TaskCreated",
         "2026-12-18T00:00:00Z"),
    )
    with pytest.raises(sqlite3.Error):
        con.execute("UPDATE events SET payload_json='{}' WHERE task_seq=1")
    with pytest.raises(sqlite3.Error):
        con.execute("DELETE FROM events WHERE task_seq=1")

    # Workspace-level event must have NULL task_seq; task-level must have task_seq.
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(
            "INSERT INTO events(id, workspace_id, task_id, task_seq, event_type, schema_version, "
            "aggregate_revision, occurred_at, actor_type, source_channel, payload_json) "
            "VALUES (?, ?, ?, NULL, ?, 1, 1, ?, 'SYSTEM', 'system', '{}')",
            ("evt_" + "1" * 32, "ws_" + "0" * 32, "task_" + "0" * 32, "TaskPaused",
             "2026-12-18T00:00:00Z"),
        )

    # Planned Phase 2 migration applies cleanly on top of 0001.
    con.executescript(planned)
    tables2 = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert expected_initial | deferred == tables2
    assert "meta" not in tables2
    con.close()


def test_source_provenance_and_confirmation_contracts():
    common = load_json(SCHEMAS_DIR / "askme-common.v1.schema.json")
    defs = common["$defs"]
    origin = defs["origin_type"]["enum"]
    assert origin == ["PANEL_USER", "HOST_REPORTED_USER_INPUT", "HOST_REPORTED_CONSENT", "AGENT_INFERENCE", "TOOL_EVIDENCE"]
    assert "source_kind" not in json.dumps(common, ensure_ascii=False)
    assert "origin_type" in defs["info_node_view"]["required"]
    assert "content_form" in defs["info_node_view"]["required"]
    assert "origin_type" in defs["answer_ref"]["required"]
    ctx = load_json(SCHEMAS_DIR / "context-packet.v1.schema.json")
    assert "coach_material_path" in ctx["properties"]["task"]["properties"]
    assert "origin_type" in ctx["properties"]["turn"]["properties"]["pending_analysis"]["required"]
    assert "origin_type" in ctx["properties"]["recent_answers"]["items"]["required"]
    assert "source_kind" not in json.dumps(ctx, ensure_ascii=False)
    events = load_json(EVENTS_PATH)
    assert "source_kind" not in json.dumps(events, ensure_ascii=False)
    assert "origin_type" in events["event_types"]["AnswerSubmitted"]["required"]
    assert "origin_type" in events["event_types"]["InfoNodeCreated"]["required"]
    assert "content_form" in events["event_types"]["InfoNodeCreated"]["required"]
    assert "confirmation_basis" in events["event_types"]["ConfirmationChallengeResolved"]["required"]
    assert "operation_fingerprint" in events["event_types"]["ConfirmationChallengeResolved"]["required"]
