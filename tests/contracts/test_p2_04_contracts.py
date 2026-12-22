"""B1 contract tests for P2-04 Host Bridge / Result / migration artifacts."""
from __future__ import annotations

import json

import pytest
from jsonschema import Draft202012Validator

from support import ROOT, load_json, schema_docs, validate_instance, errors_for

BINDING = "https://askme.local/schemas/host-binding.v1.schema.json"
WORK_ITEM = "https://askme.local/schemas/host-work-item.v1.schema.json"
OUTBOX = "https://askme.local/schemas/host-outbox.v1.schema.json"
ATTEMPT = "https://askme.local/schemas/host-delivery-attempt.v1.schema.json"
REQUEST = "https://askme.local/schemas/result-request.v1.schema.json"
ARTIFACT = "https://askme.local/schemas/result-artifact.v1.schema.json"
CLAIM = "https://askme.local/schemas/result-claim.v1.schema.json"

Z = "0" * 32
NOW = "2026-12-18T00:00:00+00:00"
HASH = "a" * 64


def _base():
    return {
        "schema_version": "1.0",
        "workspace_id": "ws_" + Z,
        "task_id": "task_" + Z,
        "created_at": NOW,
        "updated_at": NOW,
    }


def _binding(**over):
    data = {
        "schema_version": "1.0",
        "binding_id": "bind_" + Z,
        "workspace_id": "ws_" + Z,
        "task_id": "task_" + Z,
        "profile_name": "demo",
        "profile_home_hash": HASH,
        "session_key": "ses_0123456789abcdef",
        "surface": "desktop",
        "role": "PRIMARY",
        "status": "ACTIVE",
        "binding_epoch": 1,
        "created_at": NOW,
        "last_seen_at": NOW,
    }
    data.update(over)
    return data


def _work_item(**over):
    data = {
        "schema_version": "1.0",
        "work_item_id": "wi_" + Z,
        "task_id": "task_" + Z,
        "branch_id": "br_" + Z,
        "kind": "ANALYSIS",
        "answer_id": "ans_" + Z,
        "analysis_id": "ana_" + Z,
        "status": "OPEN",
        "base_task_revision": 1,
        "base_graph_revision": 1,
        "base_branch_revision": 1,
        "base_question_revision": 1,
        "idempotency_key": "idem_0001",
        "claim_attempt_count": 0,
        "claim_recovery_count": 0,
        "max_claim_recoveries": 5,
        "delivery_attempt_count": 0,
        "delivery_failure_count": 0,
        "max_delivery_attempts": 5,
        "max_delivery_failures": 5,
        "created_at": NOW,
        "updated_at": NOW,
    }
    data.update(over)
    return data


def _outbox(**over):
    data = {
        "schema_version": "1.0",
        "outbox_id": "outbox_" + Z,
        "event_id": "evt_" + Z,
        "task_id": "task_" + Z,
        "work_item_id": "wi_" + Z,
        "binding_id": "bind_" + Z,
        "binding_epoch": 1,
        "event_type": "ANALYSIS_REQUESTED",
        "payload_json": {
            "work_item_id": "wi_" + Z,
            "analysis_id": "ana_" + Z,
            "branch_id": "br_" + Z,
            "base_task_revision": 1,
            "base_graph_revision": 1,
            "purpose": "analysis",
        },
        "status": "PENDING",
        "delivery_attempt_count": 0,
        "available_at": NOW,
        "created_at": NOW,
        "updated_at": NOW,
    }
    data.update(over)
    return data


def _attempt(**over):
    data = {
        "schema_version": "1.0",
        "delivery_attempt_id": "att_" + Z,
        "work_item_id": "wi_" + Z,
        "binding_id": "bind_" + Z,
        "binding_epoch": 1,
        "attempted_at": NOW,
        "result": "ACCEPTED",
        "delivery_attempt_count_after": 1,
        "delivery_failure_count_after": 0,
    }
    data.update(over)
    return data


def _request_waiting(**over):
    data = {
        "schema_version": "1.0",
        "result_request_id": "rreq_" + Z,
        "task_id": "task_" + Z,
        "requested_by_actor_type": "PANEL_USER",
        "status": "WAITING_FOR_ANALYSIS",
        "base_graph_revision": None,
        "base_graph_hash": None,
        "base_task_revision": None,
        "snapshot_id": None,
        "work_item_id": None,
        "barrier_created_at": NOW,
        "created_at": NOW,
        "updated_at": NOW,
    }
    data.update(over)
    return data


def _request_ready(**over):
    data = _request_waiting(
        status="QUEUED",
        base_graph_revision=7,
        base_graph_hash=HASH,
        base_task_revision=20,
        snapshot_id="snap_" + Z,
        work_item_id="wi_" + Z,
        barrier_resolved_at=NOW,
        **over,
    )
    return data


def _artifact(**over):
    sections = {
        "task_restatement": "家庭 NAS 选型",
        "evidence_supported": ["证据 A"],
        "user_preferences": ["低维护"],
        "user_constraints": ["预算 3000"],
        "assumptions": ["现有网络可用"],
        "open_questions": ["是否需要 4K 转码"],
        "conflicts_and_conditions": ["预算与 4 盘位存在张力"],
        "recommendations": ["优先 2 盘位可靠方案"],
        "next_steps": ["确认硬盘数量"],
        "sources_and_versions": ["answer:ans_" + Z],
    }
    data = {
        "schema_version": "1.0",
        "result_artifact_id": "rart_" + Z,
        "task_id": "task_" + Z,
        "result_request_id": "rreq_" + Z,
        "snapshot_id": "snap_" + Z,
        "version_no": 1,
        "status": "READY",
        "graph_revision": 7,
        "graph_hash": HASH,
        "task_revision": 20,
        "content_json": sections,
        "source_refs_json": ["answer:ans_" + Z],
        "created_at": NOW,
    }
    data.update(over)
    return data


def _claim(**over):
    data = {
        "schema_version": "1.0",
        "result_claim_id": "rclaim_" + Z,
        "result_artifact_id": "rart_" + Z,
        "result_request_id": "rreq_" + Z,
        "snapshot_id": "snap_" + Z,
        "section": "EVIDENCE_SUPPORTED",
        "claim_text": "证据 A",
        "claim_kind": "EVIDENCE",
        "source_refs_json": ["answer:ans_" + Z, "info_version:infv_" + Z],
        "created_at": NOW,
    }
    data.update(over)
    return data


def test_new_schemas_are_meta_valid():
    for uri in (BINDING, WORK_ITEM, OUTBOX, ATTEMPT, REQUEST, ARTIFACT, CLAIM):
        Draft202012Validator.check_schema(schema_docs()[uri])


def test_valid_contract_samples():
    for uri, instance in [
        (BINDING, _binding()),
        (BINDING, _binding(surface="local")),
        (WORK_ITEM, _work_item()),
        (WORK_ITEM, _work_item(kind="RESULT", answer_id=None, analysis_id=None, result_request_id="rreq_" + Z)),
        (OUTBOX, _outbox()),
        (ATTEMPT, _attempt()),
        (REQUEST, _request_waiting()),
        (REQUEST, _request_ready()),
        (ARTIFACT, _artifact()),
        (CLAIM, _claim()),
    ]:
        validate_instance(instance, uri)


def test_binding_rejects_unknown_fields_and_bad_surface():
    bad = _binding(surface="random")
    assert errors_for(bad, BINDING)
    bad["surface"] = "desktop"
    bad["raw_text"] = "should not exist"
    assert errors_for(bad, BINDING)


def test_work_item_rejects_invalid_kind_shape_and_counters():
    bad = _work_item(kind="ANALYSIS", answer_id=None)
    assert errors_for(bad, WORK_ITEM)
    bad = _work_item(status="DONE")
    assert errors_for(bad, WORK_ITEM)
    bad = _work_item(delivery_failure_count=-1)
    assert errors_for(bad, WORK_ITEM)
    bad = _work_item(kind="RESULT", result_request_id=None)
    assert errors_for(bad, WORK_ITEM)


def test_outbox_rejects_raw_text_payload_and_bad_status():
    bad = _outbox(payload_json={"work_item_id": "wi_" + Z, "raw_text": "secret"})
    assert errors_for(bad, OUTBOX)
    bad = _outbox(status="ACKED")
    assert errors_for(bad, OUTBOX)


def test_delivery_attempt_requires_accepted_rejected_or_error():
    assert errors_for(_attempt(result="DONE"), ATTEMPT)
    validate_instance(_attempt(result="REJECTED", error_code="DELIVERY_REJECTED"), ATTEMPT)


def test_result_request_waiting_and_fixed_base_invariants():
    bad = _request_waiting(snapshot_id="snap_" + Z)
    assert errors_for(bad, REQUEST)
    bad = _request_ready()
    bad["snapshot_id"] = None
    assert errors_for(bad, REQUEST)


def test_result_artifact_requires_all_sections_and_versioned_refs():
    bad = _artifact()
    del bad["content_json"]["next_steps"]
    assert errors_for(bad, ARTIFACT)
    bad = _artifact(source_refs_json=["info_node:" + "0" * 32])
    assert errors_for(bad, ARTIFACT)


def test_result_claim_rejects_bare_info_node_ref():
    assert errors_for(_claim(source_refs_json=["info_node:" + "0" * 32]), CLAIM)
    validate_instance(_claim(source_refs_json=["answer:ans_" + Z]), CLAIM)


def test_plugin_skeleton_manifest_and_register():
    plugin = ROOT / "plugin" / "askme_host"
    manifest = (plugin / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: askme-host" in manifest
    assert "provides_tools: []" in manifest
    code = (plugin / "__init__.py").read_text(encoding="utf-8")
    assert "def register(ctx):" in code
    compile((plugin / "__init__.py").read_text(encoding="utf-8"), "__init__.py", "exec")
