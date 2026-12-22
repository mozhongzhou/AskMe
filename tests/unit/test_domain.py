import pytest

from askme.domain import enums
from askme.domain.invariants import classify_content_quality, is_empty_answer, validate_exit_kind
from askme.domain.provenance import (
    answer_origin_for,
    clamp_activation,
    derive_info_node_provenance,
)
from askme.domain.refs import is_valid_ref, parse_ref, resolve_refs, validate_refs
from askme.domain.state_machines import (
    ANSWER_ANALYSIS_TRANSITIONS,
    ANALYSIS_TRANSITIONS,
    CANDIDATE_SET_TRANSITIONS,
    CANDIDATE_TRANSITIONS,
    CONFLICT_TRANSITIONS,
    QUESTION_TRANSITIONS,
    REFERENCE_TRANSITIONS,
    TASK_TRANSITIONS,
    can_transition_analysis,
    can_transition_answer_analysis,
    can_transition_candidate,
    can_transition_candidate_set,
    can_transition_conflict,
    can_transition_question,
    can_transition_reference,
    can_transition_task,
    derive_turn,
)
from askme.domain.tool_policy import AuthAction, DefaultToolAuthorizationPolicy, ToolCategory
from askme.errors import ReferenceResolutionError, ValidationError


def test_state_machine_tables_cover_all_enum_values():
    assert set(TASK_TRANSITIONS) == set(enums.TaskStatus)
    assert set(CANDIDATE_SET_TRANSITIONS) == set(enums.CandidateSetStatus)
    assert set(CANDIDATE_TRANSITIONS) == set(enums.CandidateStatus)
    assert set(QUESTION_TRANSITIONS) == set(enums.QuestionStatus)
    assert set(ANALYSIS_TRANSITIONS) == set(enums.AnalysisStatus)
    assert set(ANSWER_ANALYSIS_TRANSITIONS) == set(enums.AnswerAnalysisStatus)
    assert set(CONFLICT_TRANSITIONS) == set(enums.ConflictStatus)
    assert set(REFERENCE_TRANSITIONS) == set(enums.ActivationState)


def test_task_transitions():
    assert can_transition_task("CREATED", "ACTIVE")
    assert can_transition_task("ACTIVE", "PAUSED")
    assert can_transition_task("PAUSED", "ACTIVE")
    assert not can_transition_task("PAUSED", "COMPLETED")
    assert not can_transition_task("COMPLETED", "ACTIVE")
    assert not can_transition_task("ARCHIVED", "ACTIVE")


def test_other_transitions():
    assert can_transition_candidate_set("PROPOSED", "PARTIALLY_SELECTED")
    assert can_transition_candidate_set("DEFERRED", "SELECTED")
    assert not can_transition_candidate_set("EXPIRED", "SELECTED")
    assert can_transition_candidate("PROPOSED", "SELECTED")
    assert can_transition_candidate("DEFERRED", "SELECTED")
    assert not can_transition_candidate("SELECTED", "DEFERRED")
    assert can_transition_question("QUEUED", "ACTIVE")
    assert can_transition_question("ACTIVE", "ANSWERED")
    assert not can_transition_question("ANSWERED", "ACTIVE")
    assert can_transition_analysis("PENDING", "COMMITTED")
    assert can_transition_analysis("FAILED", "COMMITTED")
    assert not can_transition_analysis("COMMITTED", "FAILED")
    assert can_transition_answer_analysis("ANALYSIS_PENDING", "ANALYSIS_FAILED")
    assert can_transition_answer_analysis("ANALYSIS_FAILED", "ANALYSIS_COMMITTED")
    assert not can_transition_answer_analysis("ANALYSIS_COMMITTED", "ANALYSIS_PENDING")
    assert can_transition_reference("PENDING_CONFIRMATION", "ACTIVE")
    assert can_transition_reference("ACTIVE", "DISABLED")
    assert can_transition_reference("DISABLED", "ACTIVE")
    assert can_transition_conflict("OPEN", "RESOLVED")
    assert not can_transition_conflict("RESOLVED", "OPEN")


def test_turn_derivation_priority_and_branches():
    assert derive_turn({"status": "PAUSED", "pending_analysis_id": "ana_x"}) == {
        "state": "PAUSED", "next_expected_action": "resume_task"
    }
    assert derive_turn({"status": "ARCHIVED"})["state"] == "ARCHIVED"
    assert derive_turn({"status": "COMPLETED"})["state"] == "COMPLETED"
    assert derive_turn({"status": "STAGE_CONVERGED"})["state"] == "CONVERGED"
    assert derive_turn({"status": "CREATED", "pending_analysis_id": "ana_x"}) == {
        "state": "ANALYSIS_PENDING", "next_expected_action": "commit_analysis"
    }
    assert derive_turn(
        {"status": "ACTIVE", "pending_analysis_id": "ana_x"},
        analysis={"status": "PENDING"},
    )["state"] == "ANALYSIS_PENDING"
    assert derive_turn(
        {"status": "ACTIVE", "pending_analysis_id": "ana_x"},
        analysis={"status": "FAILED", "last_error_json": '{"code":"STALE_REVISION"}'},
    )["state"] == "ANALYSIS_STALE"
    assert derive_turn(
        {"status": "ACTIVE", "pending_analysis_id": "ana_x"},
        analysis={"status": "FAILED", "last_error_json": '{"code":"ANALYSIS_SCHEMA_INVALID"}'},
    )["state"] == "ANALYSIS_INVALID"
    assert derive_turn(
        {"status": "ACTIVE", "pending_analysis_id": "ana_x"},
        analysis={"status": "FAILED", "last_error_json": '{"code":"RUNTIME_ERROR"}'},
    )["state"] == "ANALYSIS_FAILED"
    assert derive_turn(
        {"status": "ACTIVE", "pending_analysis_id": "ana_x", "active_candidate_set_id": "cset_x"},
        analysis={"status": "COMMITTED"},
        active_candidate_set={"status": "PROPOSED"},
    ) == {"state": "READY_FOR_SELECTION", "next_expected_action": "select_candidates"}
    assert derive_turn(
        {"status": "ACTIVE", "current_question_id": "q_x"},
        current_question={"status": "ACTIVE"},
    ) == {"state": "QUESTION_ACTIVE", "next_expected_action": "submit_answer"}
    assert derive_turn(
        {"status": "ACTIVE", "active_candidate_set_id": "cset_x"},
        active_candidate_set={"status": "PROPOSED"},
    ) == {"state": "READY_FOR_SELECTION", "next_expected_action": "select_candidates"}
    assert derive_turn({"status": "CREATED"}, candidate_set_count=0) == {
        "state": "NEEDS_INITIAL_CANDIDATES", "next_expected_action": "commit_initial_candidates"
    }
    assert derive_turn({"status": "CREATED"}, candidate_set_count=1) == {
        "state": "READY_FOR_SELECTION", "next_expected_action": "select_candidates"
    }
    assert derive_turn({"status": "ACTIVE", "active_candidate_set_id": "cset_x"},
                       active_candidate_set={"status": "SELECTED"}) == {
        "state": "NO_ACTIVE_QUESTION", "next_expected_action": "none"
    }


def test_refs_syntax_and_resolution():
    assert is_valid_ref("answer:ans_" + "a" * 32)
    assert is_valid_ref("proposal:cand_1")
    assert not is_valid_ref("https://example.com/x")
    assert not is_valid_ref("answer:bad-id")
    with pytest.raises(ReferenceResolutionError):
        parse_ref("https://example.com/x")
    validate_refs(["proposal:p1", "answer:ans_" + "a" * 32])
    with pytest.raises(ReferenceResolutionError):
        validate_refs([], require=True)

    ans = {"ans_" + "a" * 32: {"raw_text": "hi", "origin_type": "HOST_REPORTED_USER_INPUT"}}
    resolved = resolve_refs(
        ["proposal:p1", "answer:ans_" + "a" * 32],
        task_id="task_" + "b" * 32,
        proposals={"p1": {"text": "x"}},
        answers=ans,
        info_versions={},
    )
    assert [r["kind"] for r in resolved] == ["proposal", "answer"]
    with pytest.raises(ReferenceResolutionError):
        resolve_refs(["answer:ans_" + "c" * 32], task_id="task_x", proposals={}, answers=ans, info_versions={})
    with pytest.raises(ReferenceResolutionError):
        resolve_refs(["info_version:nver_" + "d" * 32], task_id="task_x", proposals={}, answers=ans, info_versions={})
    from askme.errors import EvidenceNotAvailableError
    with pytest.raises(EvidenceNotAvailableError):
        resolve_refs(["evidence:evd_" + "e" * 32], task_id="task_x", proposals={}, answers=ans, info_versions={})


def test_provenance_derivation_and_answer_origin():
    assert answer_origin_for("mcp", "HOST_AGENT") == enums.OriginType.HOST_REPORTED_USER_INPUT
    assert answer_origin_for("panel", "PANEL_USER") == enums.OriginType.PANEL_USER
    with pytest.raises(ValueError):
        answer_origin_for("mcp", "PANEL_USER")
    ans_id = "ans_" + "a" * 32
    answers = {ans_id: {"raw_text": "我预算 3000 元", "origin_type": "HOST_REPORTED_USER_INPUT"}}
    # verbatim quote from referenced answer
    o, cf = derive_info_node_provenance(
        content="预算 3000 元", source_refs=[f"answer:{ans_id}"], kind="CONSTRAINT", answers=answers
    )
    assert (o, cf) == (enums.OriginType.HOST_REPORTED_USER_INPUT, enums.ContentForm.VERBATIM_QUOTE)
    # LLM structured summary
    o, cf = derive_info_node_provenance(
        content="用户预算上限为三千元", source_refs=[f"answer:{ans_id}"], kind="CONSTRAINT", answers=answers
    )
    assert (o, cf) == (enums.OriginType.AGENT_INFERENCE, enums.ContentForm.STRUCTURED_SUMMARY)
    # inference kind
    o, cf = derive_info_node_provenance(
        content="用户可能偏保守", source_refs=[f"answer:{ans_id}"], kind="BELIEF", answers=answers
    )
    assert (o, cf) == (enums.OriginType.AGENT_INFERENCE, enums.ContentForm.INFERENCE)
    # panel author
    o, cf = derive_info_node_provenance(
        content="预算 3000 元", source_refs=[], kind="CONSTRAINT", answers=answers, panel_author=True
    )
    assert (o, cf) == (enums.OriginType.PANEL_USER, enums.ContentForm.VERBATIM_QUOTE)
    # evidence (phase 2 hook)
    o, cf = derive_info_node_provenance(
        content="quoted", source_refs=[], kind="FACT_CLAIM", answers={}, evidence_quotes={"e": "some quoted text"}
    )
    assert (o, cf) == (enums.OriginType.TOOL_EVIDENCE, enums.ContentForm.EXTERNAL_EXCERPT)


def test_activation_clamping():
    base = dict(kind="CONSTRAINT", sensitivity="NORMAL", verification="UNVERIFIED",
                origin_type="AGENT_INFERENCE", content_form="STRUCTURED_SUMMARY",
                source_refs=["answer:ans_" + "a" * 32], proposal_activation="ACTIVATE")
    state, reason = clamp_activation(**base)
    assert state == enums.ActivationState.ACTIVE
    assert clamp_activation(**{**base, "proposal_activation": "PENDING_CONFIRMATION"})[0] == enums.ActivationState.PENDING_CONFIRMATION
    assert clamp_activation(**{**base, "proposal_activation": "DO_NOT_ACTIVATE"}) == (None, "DO_NOT_ACTIVATE")
    assert clamp_activation(**{**base, "sensitivity": "SENSITIVE"})[0] == enums.ActivationState.PENDING_CONFIRMATION
    assert clamp_activation(**{**base, "kind": "BELIEF"})[0] == enums.ActivationState.PENDING_CONFIRMATION
    assert clamp_activation(**{**base, "source_refs": []})[0] == enums.ActivationState.PENDING_CONFIRMATION
    assert clamp_activation(**{**base, "content_form": "INFERENCE"})[0] == enums.ActivationState.PENDING_CONFIRMATION
    assert clamp_activation(**base, activation_policy="confirm_all")[0] == enums.ActivationState.PENDING_CONFIRMATION
    assert clamp_activation(**base, activation_policy="type_based", type_policy={"CONSTRAINT": "confirm_all"})[0] == enums.ActivationState.PENDING_CONFIRMATION
    # model cannot upgrade a downgrade
    assert clamp_activation(**{**base, "proposal_activation": "PENDING_CONFIRMATION"})[0] == enums.ActivationState.PENDING_CONFIRMATION


def test_empty_answer_rules():
    assert classify_content_quality("  ") == enums.ContentQuality.EMPTY
    assert classify_content_quality("！！？") == enums.ContentQuality.PUNCTUATION_ONLY
    assert classify_content_quality("有内容") == enums.ContentQuality.SUBSTANTIVE
    assert is_empty_answer("SKIP", "some text")
    assert is_empty_answer("FREE", "   ")
    assert not is_empty_answer("FREE", "some")
    validate_exit_kind("CHOICE", raw_text=None, selected_option_index=1)
    with pytest.raises(ValidationError):
        validate_exit_kind("CHOICE", raw_text=None, selected_option_index=None)
    with pytest.raises(ValidationError):
        validate_exit_kind("FREE", raw_text="x", selected_option_index=1)


def test_tool_authorization_policy():
    enabled = DefaultToolAuthorizationPolicy(external_retrieval_enabled=True)
    disabled = DefaultToolAuthorizationPolicy(external_retrieval_enabled=False)
    assert disabled.authorize("local", ToolCategory.LOCAL_COMPUTE, external_network=False).action == AuthAction.ALLOW
    assert disabled.authorize("web", ToolCategory.PUBLIC_READ, external_network=True).action == AuthAction.DENY
    assert disabled.authorize("web", ToolCategory.PUBLIC_READ, external_network=True).reason_code == "EXTERNAL_RETRIEVAL_DISABLED"
    assert enabled.authorize("web", ToolCategory.PUBLIC_READ, external_network=True).action == AuthAction.ALLOW
    for cat in (ToolCategory.WRITE, ToolCategory.PAYMENT, ToolCategory.SENSITIVE_SEND,
                ToolCategory.HIGH_IMPACT, ToolCategory.UNKNOWN):
        d = enabled.authorize("tool", cat, external_network=True)
        assert d.action == AuthAction.CONFIRM, cat
    # invalid category downgrades to unknown -> confirm, never auto
    assert enabled.authorize("weird", "NOT_A_CATEGORY", external_network=True).action == AuthAction.CONFIRM
