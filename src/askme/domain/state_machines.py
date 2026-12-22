"""State transition predicates for Phase 1 domain objects."""

from __future__ import annotations

from .enums import (
    AnswerAnalysisStatus,
    AnalysisStatus,
    CandidateSetStatus,
    CandidateStatus,
    ConflictStatus,
    InfoNodeScope,
    QuestionStatus,
    TaskStatus,
)

TASK_TRANSITIONS: dict[TaskStatus, set[TaskStatus]] = {
    TaskStatus.CREATED: {TaskStatus.ACTIVE, TaskStatus.PAUSED, TaskStatus.ARCHIVED},
    TaskStatus.ACTIVE: {TaskStatus.PAUSED, TaskStatus.STAGE_CONVERGED, TaskStatus.COMPLETED, TaskStatus.ARCHIVED},
    TaskStatus.PAUSED: {TaskStatus.ACTIVE, TaskStatus.ARCHIVED},
    TaskStatus.STAGE_CONVERGED: {TaskStatus.ACTIVE, TaskStatus.COMPLETED, TaskStatus.ARCHIVED},
    TaskStatus.COMPLETED: {TaskStatus.ARCHIVED},
    TaskStatus.ARCHIVED: set(),
}

CANDIDATE_SET_TRANSITIONS: dict[CandidateSetStatus, set[CandidateSetStatus]] = {
    CandidateSetStatus.PROPOSED: {
        CandidateSetStatus.PARTIALLY_SELECTED, CandidateSetStatus.SELECTED,
        CandidateSetStatus.DEFERRED, CandidateSetStatus.DISMISSED, CandidateSetStatus.EXPIRED,
    },
    CandidateSetStatus.PARTIALLY_SELECTED: {
        CandidateSetStatus.PARTIALLY_SELECTED, CandidateSetStatus.SELECTED,
        CandidateSetStatus.DEFERRED, CandidateSetStatus.DISMISSED, CandidateSetStatus.EXPIRED,
    },
    CandidateSetStatus.DEFERRED: {
        CandidateSetStatus.PARTIALLY_SELECTED, CandidateSetStatus.SELECTED,
        CandidateSetStatus.DISMISSED, CandidateSetStatus.EXPIRED,
    },
    CandidateSetStatus.SELECTED: set(),
    CandidateSetStatus.DISMISSED: set(),
    CandidateSetStatus.EXPIRED: set(),
}

CANDIDATE_TRANSITIONS: dict[CandidateStatus, set[CandidateStatus]] = {
    CandidateStatus.PROPOSED: {
        CandidateStatus.SELECTED, CandidateStatus.DEFERRED,
        CandidateStatus.DISMISSED, CandidateStatus.EXPIRED,
    },
    CandidateStatus.DEFERRED: {
        CandidateStatus.SELECTED, CandidateStatus.DISMISSED, CandidateStatus.EXPIRED,
    },
    CandidateStatus.SELECTED: set(),
    CandidateStatus.DISMISSED: set(),
    CandidateStatus.EXPIRED: set(),
}

QUESTION_TRANSITIONS: dict[QuestionStatus, set[QuestionStatus]] = {
    QuestionStatus.QUEUED: {QuestionStatus.ACTIVE, QuestionStatus.CLOSED},
    QuestionStatus.ACTIVE: {QuestionStatus.ANSWERED, QuestionStatus.CLOSED},
    QuestionStatus.ANSWERED: set(),
    QuestionStatus.CLOSED: set(),
}

ANALYSIS_TRANSITIONS: dict[AnalysisStatus, set[AnalysisStatus]] = {
    AnalysisStatus.PENDING: {AnalysisStatus.COMMITTED, AnalysisStatus.FAILED},
    AnalysisStatus.FAILED: {AnalysisStatus.COMMITTED, AnalysisStatus.FAILED},
    AnalysisStatus.COMMITTED: set(),
}

ANSWER_ANALYSIS_TRANSITIONS: dict[AnswerAnalysisStatus, set[AnswerAnalysisStatus]] = {
    AnswerAnalysisStatus.ANALYSIS_PENDING: {
        AnswerAnalysisStatus.ANALYSIS_COMMITTED, AnswerAnalysisStatus.ANALYSIS_FAILED,
    },
    AnswerAnalysisStatus.ANALYSIS_FAILED: {
        AnswerAnalysisStatus.ANALYSIS_PENDING, AnswerAnalysisStatus.ANALYSIS_COMMITTED,
    },
    AnswerAnalysisStatus.ANALYSIS_COMMITTED: set(),
}

REFERENCE_TRANSITIONS: dict[str, set[str]] = {
    "PENDING_CONFIRMATION": {"ACTIVE", "DISABLED"},
    "ACTIVE": {"DISABLED"},
    "DISABLED": {"ACTIVE"},
}

CONFLICT_TRANSITIONS: dict[ConflictStatus, set[ConflictStatus]] = {
    ConflictStatus.OPEN: {ConflictStatus.EXPLAINED_UNRESOLVED, ConflictStatus.RESOLVED, ConflictStatus.DISMISSED},
    ConflictStatus.EXPLAINED_UNRESOLVED: {ConflictStatus.RESOLVED, ConflictStatus.DISMISSED},
    ConflictStatus.RESOLVED: set(),
    ConflictStatus.DISMISSED: set(),
}


def can_transition_task(from_status: str, to_status: str) -> bool:
    try:
        return TaskStatus(to_status) in TASK_TRANSITIONS[TaskStatus(from_status)]
    except ValueError:
        return False


def can_transition_candidate_set(from_status: str, to_status: str) -> bool:
    try:
        return CandidateSetStatus(to_status) in CANDIDATE_SET_TRANSITIONS[CandidateSetStatus(from_status)]
    except ValueError:
        return False


def can_transition_candidate(from_status: str, to_status: str) -> bool:
    try:
        return CandidateStatus(to_status) in CANDIDATE_TRANSITIONS[CandidateStatus(from_status)]
    except ValueError:
        return False


def can_transition_question(from_status: str, to_status: str) -> bool:
    try:
        return QuestionStatus(to_status) in QUESTION_TRANSITIONS[QuestionStatus(from_status)]
    except ValueError:
        return False


def can_transition_analysis(from_status: str, to_status: str) -> bool:
    try:
        return AnalysisStatus(to_status) in ANALYSIS_TRANSITIONS[AnalysisStatus(from_status)]
    except ValueError:
        return False


def can_transition_answer_analysis(from_status: str, to_status: str) -> bool:
    try:
        target = AnswerAnalysisStatus(to_status) in ANSWER_ANALYSIS_TRANSITIONS[AnswerAnalysisStatus(from_status)]
        return target
    except ValueError:
        return False


def can_transition_reference(from_state: str, to_state: str) -> bool:
    return to_state in REFERENCE_TRANSITIONS.get(from_state, set())


def can_transition_conflict(from_status: str, to_status: str) -> bool:
    try:
        return ConflictStatus(to_status) in CONFLICT_TRANSITIONS[ConflictStatus(from_status)]
    except ValueError:
        return False


def assert_task_transition(from_status: str, to_status: str) -> None:
    if not can_transition_task(from_status, to_status):
        from ..errors import StateTransitionError
        raise StateTransitionError(f"cannot transition task {from_status} -> {to_status}")


# ---------------------------------------------------------------------------
# Turn derivation (documented priority order)
# ---------------------------------------------------------------------------
import json
from typing import Any, Mapping


def derive_turn(
    task: Mapping[str, Any],
    *,
    analysis: Mapping[str, Any] | None = None,
    current_question: Mapping[str, Any] | None = None,
    active_candidate_set: Mapping[str, Any] | None = None,
    candidate_set_count: int = 0,
) -> dict[str, str]:
    """Derive turn.state and turn.next_expected_action.

    Priority:
    1. terminal/paused task status
    2. pending analysis (PENDING / FAILED / STALE / COMMITTED)
    3. active question -> submit_answer
    4. active candidate set -> select_candidates
    5. CREATED with no candidate set -> commit_initial_candidates
    6. otherwise NO_ACTIVE_QUESTION / none
    """
    status = task.get("status")
    if status == "PAUSED":
        return {"state": "PAUSED", "next_expected_action": "resume_task"}
    if status == "ARCHIVED":
        return {"state": "ARCHIVED", "next_expected_action": "none"}
    if status == "COMPLETED":
        return {"state": "COMPLETED", "next_expected_action": "none"}
    if status == "STAGE_CONVERGED":
        return {"state": "CONVERGED", "next_expected_action": "none"}

    pending_analysis_id = task.get("pending_analysis_id")
    if pending_analysis_id:
        if analysis is None:
            return {"state": "ANALYSIS_PENDING", "next_expected_action": "commit_analysis"}
        a_status = analysis.get("status")
        if a_status == "PENDING":
            return {"state": "ANALYSIS_PENDING", "next_expected_action": "commit_analysis"}
        if a_status == "FAILED":
            code = None
            raw = analysis.get("last_error_json")
            if raw:
                try:
                    code = json.loads(raw).get("code") if isinstance(raw, str) else raw.get("code")
                except Exception:
                    code = None
            if code in ("STALE_REVISION", "ANSWER_SUPERSEDED"):
                return {"state": "ANALYSIS_STALE", "next_expected_action": "commit_analysis"}
            if code in ("ANALYSIS_SCHEMA_INVALID", "SCHEMA_VIOLATION", "REFERENCE_RESOLUTION_FAILED",
                        "EVIDENCE_NOT_AVAILABLE", "ANALYSIS_DOMAIN_INVALID"):
                return {"state": "ANALYSIS_INVALID", "next_expected_action": "commit_analysis"}
            return {"state": "ANALYSIS_FAILED", "next_expected_action": "commit_analysis"}
        if a_status == "COMMITTED":
            if active_candidate_set is not None and active_candidate_set.get("status") in (
                "PROPOSED", "PARTIALLY_SELECTED", "DEFERRED"
            ):
                return {"state": "READY_FOR_SELECTION", "next_expected_action": "select_candidates"}
            return {"state": "ANALYSIS_COMMITTED", "next_expected_action": "none"}

    if task.get("current_question_id") and current_question is not None:
        if current_question.get("status") == "ACTIVE":
            return {"state": "QUESTION_ACTIVE", "next_expected_action": "submit_answer"}

    active_set_id = task.get("active_candidate_set_id")
    if active_set_id and active_candidate_set is not None:
        set_status = active_candidate_set.get("status")
        if set_status in ("PROPOSED", "PARTIALLY_SELECTED", "DEFERRED"):
            return {"state": "READY_FOR_SELECTION", "next_expected_action": "select_candidates"}
        if set_status == "SELECTED":
            if task.get("current_question_id") is None:
                return {"state": "NO_ACTIVE_QUESTION", "next_expected_action": "none"}

    if status in ("CREATED", "ACTIVE") and not active_set_id and candidate_set_count == 0:
        if not task.get("current_question_id"):
            return {"state": "NEEDS_INITIAL_CANDIDATES", "next_expected_action": "commit_initial_candidates"}

    if status == "CREATED" and not active_set_id and candidate_set_count > 0:
        return {"state": "READY_FOR_SELECTION", "next_expected_action": "select_candidates"}

    return {"state": "NO_ACTIVE_QUESTION", "next_expected_action": "none"}
