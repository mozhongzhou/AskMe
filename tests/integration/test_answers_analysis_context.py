import json

import pytest

from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.application.analysis_service import AnalysisService
from askme.application.answers_service import AnswerService
from askme.application.candidates_service import CandidateService
from askme.application.context_assembler import ContextAssembler
from askme.application.recovery import doctor_verify
from askme.application.tasks_service import TaskService
from askme.config import PROJECT_ROOT, load_config
from askme.errors import AnalysisPendingError, AnalysisValidationError, StaleRevisionError


@pytest.fixture()
def env(tmp_path):
    cfg = load_config(env={}, overrides={"storage.data_dir": str(tmp_path / "home")})
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    run_migrations(db, PROJECT_ROOT / "migrations")
    yield db, cfg, TaskService(db, cfg), CandidateService(db, cfg), AnswerService(db, cfg), AnalysisService(db, cfg), ContextAssembler(db, cfg)
    db.close()


def _initial_doc(task_id, revision):
    return {
        "schema_version": "1.1", "task_id": task_id, "based_on_task_revision": revision,
        "candidates": [{
            "candidate_id": "c1", "text": "你的预算是多少？", "angle_tag": "约束",
            "why_asked": {"purpose": "确定约束", "wanted_info": "预算", "helps_with": "缩小方案"},
            "source_refs": [],
        }],
    }


def _start_question(env, answer=True):
    db, cfg, tasks, cands, answers, analysis, context = env
    created = tasks.create_task({
        "idempotency_key": "create", "expected_revision": 0,
        "head_question": "我想配一台 NAS", "workspace_name": "家庭",
    })
    w, t = created["workspace_id"], created["task"]["task_id"]
    init = cands.commit_initial_candidates({
        "idempotency_key": "init", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "candidates": _initial_doc(t, 1),
    })
    cset = init["candidate_set"]["candidate_set_id"]
    cid = init["candidate_set"]["candidates"][0]["candidate_id"]
    sel = cands.select_candidates({
        "idempotency_key": "sel", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset, "candidate_ids": [cid],
    })
    qid = sel["active_question_id"]
    if not answer:
        return w, t, qid, None, None
    sub = answers.submit_answer({
        "idempotency_key": "ans1", "expected_revision": 3, "workspace_id": w, "task_id": t,
        "question_id": qid, "exit_kind": "FREE", "raw_text": "我预算 3000 元，想低维护。",
    })
    return w, t, qid, sub["answer"]["answer_id"], sub


def _cand(text, refs, i):
    return {
        "candidate_id": f"cand{i}", "text": text, "angle_tag": "角度",
        "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
        "source_refs": refs, "options": ["选项一", "选项二"], "recommended_order": i,
    }


def _delta(task_id, answer_id, rev, proposals, relations=None, conflicts=None, premises=None, candidates=None, summary=True):
    props = list(proposals)
    if summary and not any(p.get("kind") == "DERIVED_SUMMARY" for p in props):
        props.append({
            "proposal_id": "summary-1", "kind": "DERIVED_SUMMARY",
            "content": "用户说预算 3000 元且希望低维护。",
            "source_refs": [f"answer:{answer_id}"], "sensitivity": "NORMAL",
            "task_activation_proposal": "ACTIVATE",
        })
    return {
        "schema_version": "1.1", "op_id": "op-test-0001", "task_id": task_id, "answer_id": answer_id,
        "based_on_task_revision": rev,
        "answer_feedback": {"summary": "用户给出预算与维护偏好", "heard_points": ["预算 3000", "低维护"]},
        "info_node_proposals": props,
        "relations": relations or [],
        "premise_checks": premises or [],
        "conflict_proposals": conflicts or [],
        "coverage_update": {"touched_areas": ["预算", "维护"], "open_questions": ["数据量未知"]},
        "candidate_set": {"generation_mode": "brainstorm", "candidates": candidates or []},
        "evidence_refs": [],
    }


def test_submit_answer_context_and_commit_analysis(env):
    db, cfg, tasks, cands, answers, analysis, context = env
    w, t, qid, aid, sub = _start_question(env)
    assert sub["answer"]["origin_type"] == "HOST_REPORTED_USER_INPUT"
    assert sub["answer"]["content_quality"] == "SUBSTANTIVE"
    assert sub["analysis"]["status"] == "ANALYSIS_PENDING"
    assert sub["turn"] == {"state": "ANALYSIS_PENDING", "next_expected_action": "commit_analysis"}

    pkt = context.build(workspace_id=w, task_id=t)
    assert pkt["turn"]["pending_analysis"]["raw_text"] == "我预算 3000 元，想低维护。"
    assert pkt["data_handling"]["contains_raw_user_text"] is True
    assert pkt["turn"]["pending_analysis"]["origin_type"] == "HOST_REPORTED_USER_INPUT"
    assert pkt["evidence"] == [] and pkt["todos"] == []

    proposals = [
        {
            "proposal_id": "p1", "kind": "CONSTRAINT", "content": "预算 3000 元",
            "source_refs": [f"answer:{aid}"], "sensitivity": "NORMAL",
            "verification": "UNVERIFIED", "task_activation_proposal": "ACTIVATE",
            "applicable_scope": "本次 NAS 选型", "volatility": "SEASONAL",
        },
        {
            "proposal_id": "p2", "kind": "BELIEF", "content": "用户很在意维护成本",
            "source_refs": [f"answer:{aid}"], "sensitivity": "NORMAL",
            "verification": "UNVERIFIED", "task_activation_proposal": "ACTIVATE",
        },
    ]
    candidates = [_cand("你打算存多少数据？", [f"answer:{aid}"], 1), _cand("能接受命令行维护吗？", [f"answer:{aid}"], 2)]
    delta = _delta(
        t, aid, 4, proposals,
        relations=[{"from_ref": "proposal:p1", "to_ref": "proposal:p2", "relation": "SUPPORTS", "support_level": "KEY", "rationale": "约束支撑偏好判断"}],
        premises=[{"claim_text": "用户预算约 3000 元", "status": "USER_ASSUMPTION_NOT_FACT", "source_refs": [f"answer:{aid}"], "explanation": "用户自述"}],
        conflicts=[{"node_refs": ["proposal:p1", "proposal:p2"], "conflict_kind": "VALUE_TENSION", "description": "预算与低维护可能存在张力", "conditions": "预算严格上限时"}],
        candidates=candidates,
    )
    res = analysis.commit_analysis(({
        "idempotency_key": "commit-1", "expected_revision": 4,
        "workspace_id": w, "task_id": t, "delta": delta,
    }), actor={"actor_type": "HOST_AGENT", "source_channel": "mcp",
               "actor_id": "hermes", "host_name": "hermes", "host_version": "test"})
    assert res["analysis"]["status"] == "ANALYSIS_COMMITTED"
    assert res["checkpoint_id"].startswith("ckpt_")
    assert res["turn"] == {"state": "READY_FOR_SELECTION", "next_expected_action": "select_candidates"}
    items = {i["proposal_id"] if "proposal_id" in i else i["content_form"]: i for i in res["created"]["info_nodes"]}
    nodes = res["created"]["info_nodes"]
    assert len(nodes) == 3
    n1 = next(n for n in nodes if n["content_form"] == "VERBATIM_QUOTE")
    n2 = next(n for n in nodes if n["content_form"] == "INFERENCE")
    assert n1["origin_type"] == "HOST_REPORTED_USER_INPUT" and n1["activation_state"] == "ACTIVE"
    assert n2["origin_type"] == "AGENT_INFERENCE" and n2["activation_state"] == "PENDING_CONFIRMATION"
    assert n2["created"] is True and n2["promotion_todo_id"] is None
    assert len(res["candidate_set"]["candidates"]) == 2
    assert len(res["created"]["relations"]) == 1
    assert len(res["created"]["conflicts"]) == 1
    assert len(res["created"]["premise_checks"]) == 1
    assert res["feedback"]["summary"].startswith("用户给出")
    # events + no partial rollback; doctor consistent
    assert doctor_verify(db)["ok"] is True
    # task cleared pending; context after commit only includes active node
    pkt2 = context.build(workspace_id=w, task_id=t)
    assert len(pkt2["enabled_info_versions"]) == 2
    assert any(v["content"] == "预算 3000 元" and v["origin_type"] == "HOST_REPORTED_USER_INPUT"
               for v in pkt2["enabled_info_versions"])
    assert pkt2["turn"]["pending_analysis"] is None
    assert pkt2["candidate_set"]["candidate_set_id"] == res["candidate_set"]["candidate_set_id"]
    # replay exact same request -> same response, no extra rows
    count_before = db.query_one("SELECT COUNT(*) AS c FROM events")["c"]
    again = analysis.commit_analysis({
        "idempotency_key": "commit-1", "expected_revision": 4,
        "workspace_id": w, "task_id": t, "delta": delta,
    }, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp", "actor_id": "hermes"})
    assert again == res
    assert db.query_one("SELECT COUNT(*) AS c FROM events")["c"] == count_before


def test_invalid_delta_rejects_without_partial_writes_then_retry(env):
    db, cfg, tasks, cands, answers, analysis, context = env
    w, t, qid, aid, sub = _start_question(env)
    bad = _delta(t, aid, 4, [])
    bad["extra_field"] = "not allowed"
    bad["info_node_proposals"] = [{
        "proposal_id": "p1", "kind": "CONSTRAINT", "content": "预算 3000 元",
        "source_refs": [f"answer:{aid}"], "sensitivity": "NORMAL",
        "task_activation_proposal": "ACTIVATE",
    }]
    bad["candidate_set"]["candidates"] = [_cand("Q1?", [f"answer:{aid}"], 1), _cand("Q2?", [f"answer:{aid}"], 2)]
    with pytest.raises(AnalysisValidationError) as ei:
        analysis.commit_analysis({
            "idempotency_key": "bad-1", "expected_revision": 4, "workspace_id": w, "task_id": t, "delta": bad,
        })
    assert ei.value.code == "ANALYSIS_SCHEMA_INVALID"
    assert db.query_one("SELECT COUNT(*) AS c FROM info_nodes")["c"] == 0
    assert db.query_one("SELECT COUNT(*) AS c FROM candidate_sets WHERE task_id=?", (t,))["c"] == 1
    row = db.query_one("SELECT status, attempt_count FROM analyses WHERE answer_id=?", (aid,))
    assert row["status"] == "FAILED" and row["attempt_count"] == 1
    tview = tasks.get_task(workspace_id=w, task_id=t)
    assert tview["turn"] == {"state": "ANALYSIS_INVALID", "next_expected_action": "commit_analysis"}
    # retry with corrected delta succeeds; attempt_count becomes 2
    good = _delta(t, aid, 4, [], candidates=[_cand("Q1?", [f"answer:{aid}"], 1), _cand("Q2?", [f"answer:{aid}"], 2)])
    res = analysis.commit_analysis({
        "idempotency_key": "good-1", "expected_revision": 4, "workspace_id": w, "task_id": t, "delta": good,
    })
    assert res["analysis"]["attempt_count"] == 2
    assert len(res["created"]["info_nodes"]) == 1
    assert res["created"]["info_nodes"][0]["kind"] == "DERIVED_SUMMARY"
    assert doctor_verify(db)["ok"] is True


def test_evidence_refs_rejected(env):
    db, cfg, tasks, cands, answers, analysis, context = env
    w, t, qid, aid, sub = _start_question(env)
    d = _delta(t, aid, 4, [], candidates=[_cand("Q1?", [f"answer:{aid}"], 1), _cand("Q2?", [f"answer:{aid}"], 2)])
    d["evidence_refs"] = ["evd_" + "a" * 32]
    with pytest.raises(Exception) as ei:
        analysis.commit_analysis({
            "idempotency_key": "evd-1", "expected_revision": 4, "workspace_id": w, "task_id": t, "delta": d,
        })
    assert ei.value.code == "EVIDENCE_NOT_AVAILABLE"
    assert db.query_one("SELECT status FROM analyses WHERE answer_id=?", (aid,))["status"] == "FAILED"


def test_skip_answer_creates_no_nodes(env):
    db, cfg, tasks, cands, answers, analysis, context = env
    w, t, qid, aid, sub = _start_question(env, answer=False)
    sub = answers.submit_answer({
        "idempotency_key": "skip-1", "expected_revision": 3, "workspace_id": w, "task_id": t,
        "question_id": qid, "exit_kind": "SKIP", "raw_text": "",
    })
    assert sub["answer"]["content_quality"] == "EMPTY"
    aid = sub["answer"]["answer_id"]
    pkt = context.build(workspace_id=w, task_id=t)
    assert pkt["turn"]["pending_analysis"]["exit_kind"] == "SKIP"
    # proposing info node for skip is rejected
    bad = _delta(t, aid, 4, [{
        "proposal_id": "p1", "kind": "CONSTRAINT", "content": "x", "source_refs": [f"answer:{aid}"],
        "sensitivity": "NORMAL", "task_activation_proposal": "ACTIVATE",
    }], candidates=[_cand("Q1?", [], 1), _cand("Q2?", [], 2)], summary=False)
    # source_refs answer is okay; empty answer rule must reject
    with pytest.raises(Exception) as ei:
        analysis.commit_analysis({
            "idempotency_key": "skip-bad", "expected_revision": 4, "workspace_id": w, "task_id": t, "delta": bad,
        })
    assert ei.value.code == "ANALYSIS_DOMAIN_INVALID"
    good = _delta(t, aid, 4, [], candidates=[_cand("Q1?", [], 1), _cand("Q2?", [], 2)], summary=False)
    res = analysis.commit_analysis({
        "idempotency_key": "skip-good", "expected_revision": 4, "workspace_id": w, "task_id": t, "delta": good,
    })
    assert res["created"]["info_nodes"] == []
    assert db.query_one("SELECT COUNT(*) AS c FROM info_nodes")["c"] == 0


def test_stale_revision_and_pending_answer_rule(env):
    db, cfg, tasks, cands, answers, analysis, context = env
    w, t, qid, aid, sub = _start_question(env)
    # second answer to answered question without supersedes while pending -> ANALYSIS_PENDING
    with pytest.raises(AnalysisPendingError):
        answers.submit_answer({
            "idempotency_key": "ans-2", "expected_revision": 4, "workspace_id": w, "task_id": t,
            "question_id": qid, "exit_kind": "FREE", "raw_text": "重答",
        })
    # pause + resume advances revision; old expected is stale
    tasks.pause_task({"idempotency_key": "pause", "expected_revision": 4, "workspace_id": w, "task_id": t})
    tasks.resume_task({"idempotency_key": "resume", "expected_revision": 5, "workspace_id": w, "task_id": t})
    good = _delta(t, aid, 4, [], candidates=[_cand("Q1?", [f"answer:{aid}"], 1), _cand("Q2?", [f"answer:{aid}"], 2)])
    with pytest.raises(StaleRevisionError) as ei:
        analysis.commit_analysis({
            "idempotency_key": "stale-1", "expected_revision": 4, "workspace_id": w, "task_id": t, "delta": good,
        })
    assert ei.value.details["current_revision"] == 6
    view = tasks.get_task(workspace_id=w, task_id=t)
    assert view["turn"]["state"] == "ANALYSIS_STALE"
    # correct revision retry succeeds
    good["based_on_task_revision"] = 6
    res = analysis.commit_analysis({
        "idempotency_key": "stale-fixed", "expected_revision": 6, "workspace_id": w, "task_id": t, "delta": good,
    })
    assert res["analysis"]["status"] == "ANALYSIS_COMMITTED"


def test_context_excludes_highly_sensitive_and_budgets(env):
    db, cfg, tasks, cands, answers, analysis, context = env
    w, t, qid, aid, sub = _start_question(env)
    # commit empty-proposal delta to clear pending and create active node via raw insert for filter test
    good = _delta(t, aid, 4, [], candidates=[_cand("Q1?", [f"answer:{aid}"], 1), _cand("Q2?", [f"answer:{aid}"], 2)])
    analysis.commit_analysis({
        "idempotency_key": "ctx-1", "expected_revision": 4, "workspace_id": w, "task_id": t, "delta": good,
    })
    now = "2026-01-01T00:00:00.000Z"
    # insert a HIGHLY_SENSITIVE node and an ACTIVE reference directly
    with db.transaction() as conn:
        conn.execute("INSERT INTO info_nodes(id,workspace_id,origin_task_id,scope,kind,sensitivity,created_at,updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?)", ("node_" + "f" * 32, w, t, "TASK_LOCAL", "FACT_CLAIM", "HIGHLY_SENSITIVE", now, now))
        conn.execute("INSERT INTO info_node_versions(id,info_node_id,version_no,content,verification,volatility,origin_type,content_form,source_refs_json,created_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?)", ("nver_" + "f" * 32, "node_" + "f" * 32, 1, "top secret", "UNVERIFIED", "UNKNOWN", "AGENT_INFERENCE", "STRUCTURED_SUMMARY", "[]", now))
        conn.execute("UPDATE info_nodes SET current_version_id=? WHERE id=?", ("nver_" + "f" * 32, "node_" + "f" * 32))
        conn.execute("INSERT INTO task_info_references(id,task_id,info_node_id,info_node_version_id,activation_state,activation_reason,context_visible,created_at,updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?)", ("tref_" + "f" * 32, t, "node_" + "f" * 32, "nver_" + "f" * 32, "ACTIVE", "PANEL_CONFIRMED", 1, now, now))
    pkt = context.build(workspace_id=w, task_id=t)
    assert all(v["info_node_id"] != "node_" + "f" * 32 for v in pkt["enabled_info_versions"])
    assert pkt["data_handling"]["excluded_sensitive_count"] == 1
    assert any(tr["reason"] == "SENSITIVITY" for tr in pkt["budgets"]["truncations"])
    # budget truncation
    cfg.values["context.char_budget"] = 1000
    pkt2 = context.build(workspace_id=w, task_id=t)
    assert pkt2["budgets"]["char_budget"] == 1000
    assert pkt2["budgets"]["used_chars"] <= 1000


def test_supersede_answer_and_infownode_version_append(env):
    db, cfg, tasks, cands, answers, analysis, context = env
    w, t, qid, aid, sub = _start_question(env)
    delta1 = _delta(
        t, aid, 4,
        [{
            "proposal_id": "p1", "kind": "CONSTRAINT", "content": "预算 3000 元",
            "source_refs": [f"answer:{aid}"], "sensitivity": "NORMAL",
            "task_activation_proposal": "ACTIVATE",
        }],
        candidates=[_cand("Q1?", [f"answer:{aid}"], 1), _cand("Q2?", [f"answer:{aid}"], 2)],
    )
    r1 = analysis.commit_analysis({
        "idempotency_key": "sup-commit-1", "expected_revision": 4, "workspace_id": w, "task_id": t, "delta": delta1,
    })
    node_id = r1["created"]["info_nodes"][0]["info_node_id"]
    # question is ANSWERED without pending analysis -> supersede allowed with supersedes_answer_id
    sub2 = answers.submit_answer({
        "idempotency_key": "sup-ans-2", "expected_revision": 5, "workspace_id": w, "task_id": t,
        "question_id": qid, "exit_kind": "FREE", "raw_text": "预算 3500 元，想低维护。",
        "supersedes_answer_id": aid,
    })
    aid2 = sub2["answer"]["answer_id"]
    assert aid2 != aid and sub2["analysis"]["based_on_task_revision"] == 6
    assert db.query_one("SELECT COUNT(*) AS c FROM answers WHERE task_id=?", (t,))["c"] == 2
    # invalid relation reference -> rejected, no partial writes
    bad = _delta(t, aid2, 6, [{
        "proposal_id": "p2", "kind": "CONSTRAINT", "content": "预算提高",
        "source_refs": [f"answer:{aid2}"], "sensitivity": "NORMAL",
        "task_activation_proposal": "ACTIVATE",
    }], relations=[{"from_ref": "proposal:p2", "to_ref": "answer:ans_" + "0" * 32, "relation": "SUPPORTS"}],
        candidates=[_cand("Q3?", [f"answer:{aid2}"], 1), _cand("Q4?", [f"answer:{aid2}"], 2)])
    with pytest.raises(Exception) as ei:
        analysis.commit_analysis({
            "idempotency_key": "sup-bad", "expected_revision": 6, "workspace_id": w, "task_id": t, "delta": bad,
        })
    assert ei.value.code == "REFERENCE_RESOLUTION_FAILED"
    assert db.query_one("SELECT COUNT(*) AS c FROM info_nodes")["c"] == 2
    # update existing node -> new version, old reference pinned advances; no duplicate node
    delta2 = _delta(t, aid2, 6, [{
        "proposal_id": "p2", "target_info_node_id": node_id, "kind": "CONSTRAINT",
        "content": "用户预算约 3500 元", "source_refs": [f"answer:{aid2}"],
        "sensitivity": "NORMAL", "task_activation_proposal": "ACTIVATE",
    }], candidates=[_cand("Q3?", [f"answer:{aid2}"], 1), _cand("Q4?", [f"answer:{aid2}"], 2)])
    r2 = analysis.commit_analysis({
        "idempotency_key": "sup-commit-2", "expected_revision": 6, "workspace_id": w, "task_id": t, "delta": delta2,
    })
    node = next(n for n in r2["created"]["info_nodes"] if n["info_node_id"] == node_id)
    assert node["info_node_id"] == node_id and node["created"] is False and node["version_no"] == 2
    assert db.query_one("SELECT COUNT(*) AS c FROM info_nodes")["c"] == 3
    events = [e["event_type"] for e in db.query("SELECT event_type FROM events WHERE task_id=? ORDER BY task_seq", (t,))]
    assert "InfoReferenceVersionAdvanced" in events
    # context reflects new version
    pkt = context.build(workspace_id=w, task_id=t)
    assert any(v["content"] == "用户预算约 3500 元" for v in pkt["enabled_info_versions"])


def test_context_is_deterministic_except_ids_and_time(env):
    db, cfg, tasks, cands, answers, analysis, context = env
    w, t, qid, aid, sub = _start_question(env)
    p1 = context.build(workspace_id=w, task_id=t)
    p2 = context.build(workspace_id=w, task_id=t)
    for k in ("context_revision", "generated_at"):
        p1.pop(k); p2.pop(k)
    assert p1 == p2


def test_substantive_answer_requires_exactly_one_one_sentence_summary_node(env):
    db, cfg, tasks, cands, answers, analysis, context = env
    w, t, qid, aid, sub = _start_question(env)
    cands_tail = [_cand("Q1?", [f"answer:{aid}"], 1), _cand("Q2?", [f"answer:{aid}"], 2)]

    # 1) missing DERIVED_SUMMARY -> rejected, no info nodes, attempt recorded
    missing = _delta(t, aid, 4, [], candidates=cands_tail, summary=False)
    with pytest.raises(Exception) as ei:
        analysis.commit_analysis({
            "idempotency_key": "sum-missing", "expected_revision": 4,
            "workspace_id": w, "task_id": t, "delta": missing,
        })
    assert ei.value.code == "ANALYSIS_DOMAIN_INVALID" and "DERIVED_SUMMARY" in str(ei.value)
    assert db.query_one("SELECT COUNT(*) AS c FROM info_nodes")["c"] == 0

    def summary(pid, content, refs=None):
        return {
            "proposal_id": pid, "kind": "DERIVED_SUMMARY", "content": content,
            "source_refs": refs if refs is not None else [f"answer:{aid}"],
            "sensitivity": "NORMAL", "task_activation_proposal": "ACTIVATE",
        }

    # 2) two summaries -> rejected
    two = _delta(t, aid, 4, [summary("s1", "用户说预算 3000 元。"), summary("s2", "用户希望低维护。")],
                 candidates=cands_tail, summary=False)
    with pytest.raises(Exception) as ei:
        analysis.commit_analysis({
            "idempotency_key": "sum-two", "expected_revision": 4,
            "workspace_id": w, "task_id": t, "delta": two,
        })
    assert ei.value.code == "ANALYSIS_DOMAIN_INVALID" and "DERIVED_SUMMARY" in str(ei.value)

    # 3) more than one sentence -> rejected
    multi = _delta(t, aid, 4, [summary("s1", "用户预算 3000 元。用户希望低维护。")],
                   candidates=cands_tail, summary=False)
    with pytest.raises(Exception) as ei:
        analysis.commit_analysis({
            "idempotency_key": "sum-multi", "expected_revision": 4,
            "workspace_id": w, "task_id": t, "delta": multi,
        })
    assert ei.value.code == "ANALYSIS_DOMAIN_INVALID" and "一句话" in str(ei.value)

    # 4) summary must cite the current answer
    wrong_ref = _delta(t, aid, 4, [summary("s1", "用户预算 3000 元。", refs=[f"task:{t}"])],
                       candidates=cands_tail, summary=False)
    with pytest.raises(Exception) as ei:
        analysis.commit_analysis({
            "idempotency_key": "sum-ref", "expected_revision": 4,
            "workspace_id": w, "task_id": t, "delta": wrong_ref,
        })
    assert ei.value.code == "ANALYSIS_DOMAIN_INVALID" and "current answer" in str(ei.value)
    assert db.query_one("SELECT COUNT(*) AS c FROM info_nodes")["c"] == 0

    # 5) valid single-sentence summary commits as the primary InfoNode
    good = _delta(t, aid, 4, [summary("s1", "用户预算 3000 元并希望低维护。")],
                  candidates=cands_tail, summary=False)
    res = analysis.commit_analysis({
        "idempotency_key": "sum-good", "expected_revision": 4,
        "workspace_id": w, "task_id": t, "delta": good,
    })
    assert res["analysis"]["status"] == "ANALYSIS_COMMITTED"
    nodes = res["created"]["info_nodes"]
    assert len(nodes) == 1 and nodes[0]["kind"] == "DERIVED_SUMMARY"
    version = db.query_one(
        "SELECT content FROM info_node_versions WHERE id=?", (nodes[0]["version_id"],)
    )
    assert version["content"] == "用户预算 3000 元并希望低维护。"
    assert doctor_verify(db)["ok"] is True



def test_question_relations_commit_context_graph_and_limits(env):
    db, cfg, tasks, cands, answers, analysis, context = env
    from askme.application.tx import UnitOfWork
    from askme.ids import new_id
    from askme.timeutil import now_iso
    w, t, q1, aid, sub = _start_question(env)
    qr = db.query_one("SELECT * FROM question_nodes WHERE id=?", (q1,))
    q2 = new_id("q")
    uow = UnitOfWork(db)
    with uow.transaction():
        uow.execute(
            "INSERT INTO question_nodes(id, task_id, branch_id, generation_mode, queue_position, text, "
            "why_purpose, why_wanted_info, why_helps_with, options_json, status, created_at, revision, questioning_method) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (q2, t, qr["branch_id"], qr["generation_mode"], 2, "你打算存多少数据？",
             "p", "w", "h", "[]", "QUEUED", now_iso(), 1, qr["questioning_method"]),
        )
    rev = int(db.query_one("SELECT revision FROM tasks WHERE id=?", (t,))["revision"])
    delta = _delta(t, aid, rev, [], candidates=[_cand("还考虑功耗吗？", [f"answer:{aid}"], 1)])
    delta["question_relations"] = [{
        "from_ref": f"question:{q1}", "to_ref": f"question:{q2}",
        "relation": "REFINES", "rationale": "当前问题把原问题细化到预算与维护约束。",
    }]
    res = analysis.commit_analysis({
        "idempotency_key": "qr-commit", "expected_revision": rev, "workspace_id": w, "task_id": t, "delta": delta,
    }, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp", "actor_id": "hermes"})
    rels = res["created"]["question_relations"]
    assert len(rels) == 1
    assert rels[0]["short_label"] == "细化" and rels[0]["relation"] == "REFINES"
    assert rels[0]["from_question_id"] == q1 and rels[0]["to_question_id"] == q2
    pkt = context.build(workspace_id=w, task_id=t)
    assert pkt["question_relations"][0]["short_label"] == "细化"
    from askme.application.graph_projection import build_task_graph
    trow = db.query_one("SELECT * FROM tasks WHERE id=?", (t,))
    graph = build_task_graph(UnitOfWork(db), trow)
    qedges = [e for e in graph["edges"] if e["relation"] == "question_relation"]
    assert len(qedges) == 1
    assert qedges[0]["data"]["label"] == "细化" and qedges[0]["data"]["kind"] == "REFINES"
    assert qedges[0]["source"] == f"question:{q1}" and qedges[0]["target"] == f"question:{q2}"
    assert "question_relation" in graph["meta"]["relation_types"]


def test_learning_strategy_catalog_context_and_signal(env):
    import json
    from askme.application.learning_strategies import STRATEGIES, list_strategies
    from askme.application.tx import UnitOfWork
    from askme.application.graph_projection import build_task_graph
    from askme.timeutil import now_iso
    db, cfg, tasks, cands, answers, analysis, context = env
    assert len(STRATEGIES) == 16
    ids = [s["id"] for s in list_strategies()]
    for expected in ("adaptive", "prereq_backward", "mastery", "scaffolding", "socratic",
                     "feynman_teachback", "paper_3pass", "case_pbl", "project_based",
                     "inquiry", "contrastive", "retrieval_spaced", "interleaving",
                     "concept_map", "metacognition", "exam_drill"):
        assert expected in ids
    for item in list_strategies():
        assert item["instruction"].strip() and item["loop"]
    w, t, qid, aid, sub = _start_question(env)
    pkt = context.build(workspace_id=w, task_id=t)
    assert pkt["learning_strategy"]["id"] == "adaptive"
    assert "统一进度信号" in pkt["learning_strategy"]["instruction"]
    uow = UnitOfWork(db)
    with uow.transaction():
        uow.execute(
            "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
            (t, "learning.strategy", json.dumps("prereq_backward"), now_iso()),
        )
    pkt2 = context.build(workspace_id=w, task_id=t)
    assert pkt2["learning_strategy"]["id"] == "prereq_backward"
    assert "先修倒推" in pkt2["learning_strategy"]["instruction"]
    rev = int(db.query_one("SELECT revision FROM tasks WHERE id=?", (t,))["revision"])
    delta = _delta(t, aid, rev, [], candidates=[_cand("先修基础是什么？", [f"answer:{aid}"], 1)])
    delta["answer_feedback"]["strategy_signal"] = {
        "verdict": "NOT_YET", "next_move": "DEEPER", "note": "基础概念未建立，需拆先修。",
    }
    res = analysis.commit_analysis({
        "idempotency_key": "learn-sig", "expected_revision": rev, "workspace_id": w, "task_id": t, "delta": delta,
    }, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp", "actor_id": "hermes"})
    assert res["feedback"]["strategy_signal"]["verdict"] == "NOT_YET"
    row = db.query_one("SELECT * FROM question_learning_states WHERE question_id=?", (qid,))
    assert row["verdict"] == "NOT_YET" and row["next_move"] == "DEEPER"
    graph = build_task_graph(uow, db.query_one("SELECT * FROM tasks WHERE id=?", (t,)))
    qnode = next(n for n in graph["nodes"] if n["type"] == "Question" and n["ref_id"] == qid)
    assert qnode["data"]["learning_state"]["verdict"] == "NOT_YET"
    pkt3 = context.build(workspace_id=w, task_id=t)
    hist = next(q for q in pkt3["question_history"] if q["question_id"] == qid)
    assert hist["verdict"] == "NOT_YET" and hist["next_move"] == "DEEPER"


def test_prereq_backward_engine_creates_dag_and_recommends_retry(env):
    import json
    from askme.application.tx import UnitOfWork
    from askme.application.learning_strategies import get_engine
    from askme.application.learning_strategies.engine_base import save_task_state
    from askme.timeutil import now_iso
    db, cfg, tasks, cands, answers, analysis, context = env
    w, t, q1, aid, sub = _start_question(env)
    uow0 = UnitOfWork(db)
    with uow0.transaction():
        uow0.execute(
            "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
            (t, "learning.strategy", json.dumps("prereq_backward"), now_iso()),
        )
    rev = int(db.query_one("SELECT revision FROM tasks WHERE id=?", (t,))["revision"])
    delta = _delta(t, aid, rev, [], candidates=[_cand("先修：Q、K、V 分别是什么？", [f"answer:{aid}"], 1)])
    delta["answer_feedback"]["strategy_signal"] = {"verdict": "NOT_YET", "next_move": "DEEPER", "note": "概念未建立"}
    analysis.commit_analysis({
        "idempotency_key": "prereq-a1", "expected_revision": rev, "workspace_id": w, "task_id": t, "delta": delta,
    }, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp", "actor_id": "hermes"})
    csid = db.query_one("SELECT id FROM candidate_sets WHERE task_id=? ORDER BY created_at DESC, id DESC LIMIT 1", (t,))["id"]
    cand_id = db.query_one("SELECT id FROM question_candidates WHERE candidate_set_id=? LIMIT 1", (csid,))["id"]
    rev2 = int(db.query_one("SELECT revision FROM tasks WHERE id=?", (t,))["revision"])
    cands.select_candidates({
        "idempotency_key": "prereq-sel", "expected_revision": rev2, "workspace_id": w, "task_id": t,
        "candidate_set_id": csid, "candidate_ids": [cand_id],
    })
    q2 = db.query_one("SELECT created_question_id FROM question_candidates WHERE id=?", (cand_id,))["created_question_id"]
    pr = db.query_one("SELECT * FROM question_prerequisites WHERE task_id=?", (t,))
    assert pr is not None and pr["goal_question_id"] == q1 and pr["prerequisite_question_id"] == q2
    from askme.application.graph_projection import build_task_graph
    g = build_task_graph(UnitOfWork(db), db.query_one("SELECT * FROM tasks WHERE id=?", (t,)))
    pedge = next(e for e in g["edges"] if e["relation"] == "parent_of"
                 and e["source"] == f"question:{q1}" and e["target"] == f"question:{q2}")
    assert pedge["data"]["label"] == "先修" and pedge["data"]["prerequisite"] is True
    pkt = context.build(workspace_id=w, task_id=t)
    cs = pkt["learning_strategy"]["context_state"]
    assert cs["prerequisites"] and cs["recommended"]["question_id"] == q2
    assert any(i["question_id"] == q2 for i in cs["frontier"])
    uow = UnitOfWork(db)
    plan = get_engine("prereq_backward").plan(uow, t)
    assert plan["mode"] == "prerequisite_tree" and plan["recommendation"]["question_id"] == q2
    # Answer the prerequisite as mastered → parent goal should become retry-ready.
    rev3 = int(db.query_one("SELECT revision FROM tasks WHERE id=?", (t,))["revision"])
    a2 = answers.submit_answer({
        "idempotency_key": "prereq-ans2", "expected_revision": rev3, "workspace_id": w, "task_id": t,
        "question_id": q2, "exit_kind": "FREE", "raw_text": "Q 查询、K 键、V 值。",
    })["answer"]["answer_id"]
    rev4 = int(db.query_one("SELECT revision FROM tasks WHERE id=?", (t,))["revision"])
    delta2 = _delta(t, a2, rev4, [], candidates=[_cand("那点积是什么？", [f"answer:{a2}"], 2)])
    delta2["answer_feedback"]["strategy_signal"] = {"verdict": "MASTERED", "next_move": "RETRY", "note": "能准确解释 QKV"}
    analysis.commit_analysis({
        "idempotency_key": "prereq-a2", "expected_revision": rev4, "workspace_id": w, "task_id": t, "delta": delta2,
    }, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp", "actor_id": "hermes"})
    plan2 = get_engine("prereq_backward").plan(UnitOfWork(db), t)
    assert plan2["recommendation"]["question_id"] == q1
    assert plan2["recommendation"]["action"] == "retry"
    cs2 = context.build(workspace_id=w, task_id=t)["learning_strategy"]["context_state"]
    assert any(i["question_id"] == q1 for i in cs2["retry_ready"])


def test_mastery_scaffolding_retrieval_exam_engines(env):
    import json
    from askme.application.tx import UnitOfWork
    from askme.application.learning_strategies import get_engine
    from askme.timeutil import now_iso
    db, cfg, tasks, cands, answers, analysis, context = env
    w, t, qid, aid, sub = _start_question(env)
    uow = UnitOfWork(db)
    with uow.transaction():
        uow.execute(
            "INSERT INTO question_learning_states(question_id, task_id, verdict, next_move, note, updated_at) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(question_id) DO UPDATE SET verdict=excluded.verdict, next_move=excluded.next_move",
            (qid, t, "NOT_YET", "CONTINUE", "初始", now_iso()),
        )

    # Mastery: first MASTERED is not yet effective; second consecutive MASTERED is.
    eng = get_engine("mastery")
    with uow.transaction():
        eng.on_analysis(uow, t, qid, {"verdict": "MASTERED", "next_move": "CONTINUE"}, {}, now_iso())
    row = db.query_one("SELECT * FROM question_learning_states WHERE question_id=?", (qid,))
    assert json.loads(row["strategy_data_json"])["mastered_effective"] is False
    assert row["next_move"] == "REVIEW"
    with uow.transaction():
        eng.on_analysis(uow, t, qid, {"verdict": "MASTERED", "next_move": "CONTINUE"}, {}, now_iso())
    assert json.loads(db.query_one("SELECT strategy_data_json FROM question_learning_states WHERE question_id=?", (qid,))["strategy_data_json"])["mastered_effective"] is True

    # Scaffolding: NOT_YET raises hint level (capped at 3) and sets HINT.
    sc = get_engine("scaffolding")
    for expected in (1, 2, 3, 3):
        with uow.transaction():
            sc.on_analysis(uow, t, qid, {"verdict": "NOT_YET", "next_move": "CONTINUE"}, {}, now_iso())
        d = json.loads(db.query_one("SELECT strategy_data_json FROM question_learning_states WHERE question_id=?", (qid,))["strategy_data_json"])
        assert d["hint_level"] == expected
    assert db.query_one("SELECT next_move FROM question_learning_states WHERE question_id=?", (qid,))["next_move"] == "HINT"

    # Retrieval: schedule stored and surfaced in context/plan.
    ret = get_engine("retrieval_spaced")
    with uow.transaction():
        ret.on_analysis(uow, t, qid, {"verdict": "MASTERED", "next_move": "CONTINUE"}, {}, now_iso())
    d = json.loads(db.query_one("SELECT strategy_data_json FROM question_learning_states WHERE question_id=?", (qid,))["strategy_data_json"])
    assert d["review_due_at"] and d["review_interval_days"] == 1
    assert ret.context_state(uow, t)["upcoming_reviews"] or ret.context_state(uow, t)["due_reviews"]

    # Exam drill: error tag counts + weak tags.
    ex = get_engine("exam_drill")
    with uow.transaction():
        ex.on_analysis(uow, t, qid, {"verdict": "NOT_YET", "next_move": "REVIEW", "error_tag": "CALC"}, {}, now_iso())
    cs = ex.context_state(uow, t)
    assert cs["error_counts"].get("CALC") == 1 and cs["weak_tags"][0]["tag"] == "CALC"
    plan = ex.plan(uow, t)
    assert any("计算失误 1" in c for c in plan["summary"]["chips"])


def test_learning_context_budget_truncates_instruction_and_state(env):
    import json
    from askme.application.tx import UnitOfWork
    from askme.timeutil import now_iso
    db, cfg, tasks, cands, answers, analysis, context = env
    w, t, qid, aid, sub = _start_question(env)
    uow = UnitOfWork(db)
    with uow.transaction():
        uow.execute(
            "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
            (t, "learning.strategy", json.dumps("prereq_backward"), now_iso()),
        )
    cfg.values["context.learning_strategy_instruction_budget"] = 80
    cfg.values["context.learning_context_state_budget"] = 100
    pkt = context.build(workspace_id=w, task_id=t)
    ls = pkt["learning_strategy"]
    assert len(ls["instruction"]) <= 80 and ls["instruction"].endswith("…")
    assert len(json.dumps(ls["context_state"], ensure_ascii=False, separators=(",", ":"))) <= 100
    sections = {tr["section"]: tr for tr in pkt["budgets"]["truncations"]}
    assert "learning_strategy.instruction" in sections
    assert "learning_strategy.context_state" in sections
    assert sections["learning_strategy.instruction"]["reason"] == "BUDGET"
    assert sections["learning_strategy.context_state"]["omitted_count"] >= 1


def test_plan_depth_cap_and_question_cap(env):
    import json
    from askme.application.learning_strategies import get_engine
    from askme.application.learning_strategies.engine_base import (
        MAX_DEPTH, MAX_PLAN_QUESTIONS, _depth_map, build_question_items,
    )
    db, cfg, tasks, cands, answers, analysis, context = env
    rows = [{"id": f"q{i}", "parent_question_id": (f"q{i-1}" if i else None)} for i in range(80)]
    depths = _depth_map(rows, [])
    assert max(depths.values()) <= MAX_DEPTH
    assert depths["q0"] == 0
    cyclic = [{"id": "a", "parent_question_id": "b"}, {"id": "b", "parent_question_id": "a"}]
    d2 = _depth_map(cyclic, [])
    assert max(d2.values()) <= MAX_DEPTH
    w, t, qid, aid, sub = _start_question(env)
    qrow = db.query_one("SELECT branch_id FROM question_nodes WHERE id=?", (qid,))
    from askme.application.tx import UnitOfWork
    from askme.timeutil import now_iso
    uow = UnitOfWork(db)
    now = now_iso()
    with uow.transaction():
        params = []
        for i in range(430):
            params.append((f"qbulk{i:04d}", t, qrow["branch_id"], None, None, None, "brainstorm", i + 100,
                           f"批量问题 {i}", "p", "w", "h", "[]", "QUEUED", 1, now))
        uow.executemany(
            "INSERT INTO question_nodes(id, task_id, branch_id, parent_question_id, candidate_set_id, source_candidate_id, "
            "generation_mode, queue_position, text, why_purpose, why_wanted_info, why_helps_with, options_json, "
            "status, revision, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            params,
        )
    items, _ = build_question_items(uow, t)
    assert len(items) <= MAX_PLAN_QUESTIONS
    plan = get_engine("adaptive").plan(uow, t)
    assert len(plan["items"]) <= MAX_PLAN_QUESTIONS


def test_learning_plan_pagination_metadata(env):
    db, cfg, tasks, cands, answers, analysis, context = env
    w, t, qid, aid, sub = _start_question(env)
    from askme.application.learning_strategies import get_engine
    from askme.application.learning_strategies.engine_base import build_question_items
    from askme.application.tx import UnitOfWork
    uow = UnitOfWork(db)
    items, _ = build_question_items(uow, t)
    assert len(items) == 1
    plan = get_engine("adaptive").plan(uow, t)
    assert plan["items"][0]["question_id"] == qid


def test_retrieval_spaced_auto_review_queue_roundtrip(env):
    import json
    from askme.application.tx import UnitOfWork
    from askme.application.review_queue_service import ensure_due_reviews, ensure_due_reviews_for_task
    from askme.timeutil import now_iso
    db, cfg, tasks, cands, answers, analysis, context = env
    w, t, qid, aid, sub = _start_question(env)
    uow = UnitOfWork(db)
    with uow.transaction():
        uow.execute(
            "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
            (t, "learning.strategy", json.dumps("retrieval_spaced"), now_iso()),
        )
        uow.execute(
            "INSERT INTO question_learning_states(question_id, task_id, verdict, next_move, note, updated_at, strategy_data_json) "
            "VALUES (?,?,?,?,?,?,?)",
            (qid, t, "NOT_YET", "REVIEW", "待复习", now_iso(),
             json.dumps({"review_due_at": "2020-01-01T00:00:00Z", "review_interval_days": 1, "review_count": 0, "lapses": 1})),
        )
    created = ensure_due_reviews_for_task(db, t)
    assert created is not None and created["source_question_id"] == qid
    rqid = created["question_id"]
    qrow = db.query_one("SELECT * FROM question_nodes WHERE id=?", (rqid,))
    assert qrow["status"] == "ACTIVE" and qrow["text"].startswith("复习：")
    assert qrow["parent_question_id"] == qid
    rq = db.query_one("SELECT * FROM review_queue WHERE review_question_id=?", (rqid,))
    assert rq["status"] == "ENQUEUED"
    # while an active question exists, no second review is created
    assert ensure_due_reviews_for_task(db, t) is None
    # Answer the review question as MASTERED → source schedule moves into the future and queue row is DONE.
    rev = int(db.query_one("SELECT revision FROM tasks WHERE id=?", (t,))["revision"])
    a2 = answers.submit_answer({
        "idempotency_key": "rev-ans", "expected_revision": rev, "workspace_id": w, "task_id": t,
        "question_id": rqid, "exit_kind": "FREE", "raw_text": "闭卷答对了。",
    })["answer"]["answer_id"]
    rev2 = int(db.query_one("SELECT revision FROM tasks WHERE id=?", (t,))["revision"])
    delta = _delta(t, a2, rev2, [], candidates=[_cand("继续下一题？", [f"answer:{a2}"], 1)])
    delta["answer_feedback"]["strategy_signal"] = {"verdict": "MASTERED", "next_move": "CONTINUE", "note": "复习答对"}
    analysis.commit_analysis({
        "idempotency_key": "rev-commit", "expected_revision": rev2, "workspace_id": w, "task_id": t, "delta": delta,
    }, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp", "actor_id": "hermes"})
    rq2 = db.query_one("SELECT * FROM review_queue WHERE id=?", (rq["id"],))
    assert rq2["status"] == "DONE" and rq2["done_at"]
    src_data = json.loads(db.query_one(
        "SELECT strategy_data_json FROM question_learning_states WHERE question_id=?", (qid,)
    )["strategy_data_json"])
    assert src_data["review_due_at"] > "2020-01-01T00:00:00Z"
    # No immediate re-enqueue while the rescheduled due date is in the future.
    assert ensure_due_reviews_for_task(db, t) is None


def test_composite_strategy_context_plan_and_state(env):
    import json
    from askme.application.tx import UnitOfWork
    from askme.application.learning_strategies.composition import CompositeEngine, get_task_engine
    from askme.timeutil import now_iso
    db, cfg, tasks, cands, answers, analysis, context = env
    w, t, qid, aid, sub = _start_question(env)
    uow = UnitOfWork(db)
    with uow.transaction():
        for key, value in (("learning.strategy", "prereq_backward"),
                           ("learning.strategy_modifiers", ["scaffolding", "feynman_teachback"])):
            uow.execute(
                "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
                (t, key, json.dumps(value), now_iso()),
            )
    pkt = context.build(workspace_id=w, task_id=t)
    ls = pkt["learning_strategy"]
    assert ls["id"] == "prereq_backward+scaffolding+feynman_teachback"
    assert "支架式" in ls["name"] and "费曼" in ls["name"]
    assert "组合增强" in ls["instruction"] and "支架式" in ls["instruction"]
    assert set(ls["context_state"]["modifiers"].keys()) == {"scaffolding", "feynman_teachback"}
    engine = get_task_engine(uow, t)
    assert isinstance(engine, CompositeEngine)
    with uow.transaction():
        uow.execute(
            "INSERT INTO question_learning_states(question_id, task_id, verdict, next_move, note, updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (qid, t, "NOT_YET", "CONTINUE", "x", now_iso()),
        )
        engine.on_analysis(uow, t, qid, {"verdict": "NOT_YET", "next_move": "DEEPER", "note": "未懂"}, {}, now_iso())
    data = json.loads(uow.query_one(
        "SELECT strategy_data_json FROM question_learning_states WHERE question_id=?", (qid,)
    )["strategy_data_json"])
    assert data["hint_level"] == 1 and data["teach_rounds"] == 1
    plan = engine.plan(uow, t)
    assert plan["strategy_id"] == "prereq_backward+scaffolding+feynman_teachback"
    assert plan["base_strategy_id"] == "prereq_backward"
    assert {m["id"] for m in plan["modifiers"]} == {"scaffolding", "feynman_teachback"}
    assert any("支架式" in chip for chip in plan["summary"]["chips"])

def test_context_output_language_follows_user_text_not_ui_language(env):
    db, cfg, tasks, cands, answers, analysis, context = env
    created = tasks.create_task({
        "idempotency_key": "create-en", "expected_revision": 0,
        "head_question": "How should I choose a low-maintenance home NAS?", "workspace_name": "Home",
    })
    w, t = created["workspace_id"], created["task"]["task_id"]
    init = cands.commit_initial_candidates({
        "idempotency_key": "init-en", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "candidates": {
            "schema_version": "1.1", "task_id": t, "based_on_task_revision": 1,
            "candidates": [{
                "candidate_id": "c1", "text": "What is your budget?", "angle_tag": "Budget",
                "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
                "source_refs": [],
            }],
        },
    })
    sel = cands.select_candidates({
        "idempotency_key": "sel-en", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": init["candidate_set"]["candidate_set_id"],
        "candidate_ids": [init["candidate_set"]["candidates"][0]["candidate_id"]],
    })
    answers.submit_answer({
        "idempotency_key": "ans-en", "expected_revision": 3, "workspace_id": w, "task_id": t,
        "question_id": sel["active_question_id"], "exit_kind": "FREE",
        "raw_text": "Around 3000 CNY and I prefer minimal maintenance.",
    })
    pkt = context.build(workspace_id=w, task_id=t)
    assert pkt["output_language"] == "en"
    assert "Output language (global hard rule)" in pkt["language_directive"]
    pending = pkt["turn"]["pending_analysis"]
    assert pending["questioning_method_instruction"].endswith(pkt["language_directive"])
    assert pkt["learning_strategy"]["instruction"].endswith(pkt["language_directive"])
    # User text and existing Chinese instruction stay verbatim; only the directive is appended.
    assert pending["raw_text"] == "Around 3000 CNY and I prefer minimal maintenance."
    # Schema contract: optional fields are declared.
    schema = json.loads((PROJECT_ROOT / "schemas" / "context-packet.v1.schema.json").read_text(encoding="utf-8"))
    assert schema["properties"]["output_language"]["enum"] == ["zh", "en"]
    assert "language_directive" in schema["properties"]
