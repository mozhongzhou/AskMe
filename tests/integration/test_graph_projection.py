import json
from collections import deque

import pytest
from fastapi.testclient import TestClient

from askme.adapters.http.app import create_app
from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.application.analysis_service import AnalysisService
from askme.application.answers_service import AnswerService
from askme.application.auth_service import AuthService
from askme.application.candidates_service import CandidateService
from askme.application.tasks_service import TaskService
from askme.config import PROJECT_ROOT, load_config


def _initial_candidates(task_id, rev):
    return {
        "schema_version": "1.1", "task_id": task_id, "based_on_task_revision": rev,
        "candidates": [
            {"candidate_id": "c1", "text": "系统主要管理哪些知识？", "angle_tag": "知识类型",
             "why_asked": {"purpose": "p1", "wanted_info": "w1", "helps_with": "h1"}, "source_refs": []},
            {"candidate_id": "c2", "text": "日常如何记录知识？", "angle_tag": "使用习惯",
             "why_asked": {"purpose": "p2", "wanted_info": "w2", "helps_with": "h2"}, "source_refs": []},
            {"candidate_id": "c3", "text": "更看重自动还是可控？", "angle_tag": "优先级",
             "why_asked": {"purpose": "p3", "wanted_info": "w3", "helps_with": "h3"}, "source_refs": []},
        ],
    }


def _seed():
    cfg = load_config(env={}, overrides={"storage.data_dir": str(_seed.tmp / "home"), "server.port": 18741})
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    run_migrations(db, PROJECT_ROOT / "migrations")
    tasks = TaskService(db, cfg)
    cands = CandidateService(db, cfg)
    answers = AnswerService(db, cfg)
    analysis = AnalysisService(db, cfg)
    auth = AuthService(db, cfg.runtime_dir)

    c = tasks.create_task({
        "idempotency_key": "graph-create-0001", "expected_revision": 0,
        "head_question": "设计个人 AI 知识管理系统", "workspace_name": "个人 AI 知识管理",
        "opening_mode": "opening_set",
    })
    ws, t = c["workspace_id"], c["task"]["task_id"]
    ini = cands.commit_initial_candidates({
        "idempotency_key": "graph-init-0001", "expected_revision": 1, "workspace_id": ws, "task_id": t,
        "candidates": _initial_candidates(t, 1),
    })
    cset1 = ini["candidate_set"]["candidate_set_id"]
    c1 = ini["candidate_set"]["candidates"][0]["candidate_id"]
    sel1 = cands.select_candidates({
        "idempotency_key": "graph-select-0001", "expected_revision": 2, "workspace_id": ws, "task_id": t,
        "candidate_set_id": cset1, "candidate_ids": [c1],
    })
    q1 = sel1["active_question_id"]
    ans = answers.submit_answer({
        "idempotency_key": "graph-answer-0001", "expected_revision": 3, "workspace_id": ws, "task_id": t,
        "question_id": q1, "exit_kind": "FREE", "raw_text": "SECRET RAW TEXT NEVER IN GRAPH",
    })
    aid = ans["answer"]["answer_id"]
    delta = {
        "schema_version": "1.1", "op_id": "graph-op-0001", "task_id": t, "answer_id": aid,
        "based_on_task_revision": 4,
        "answer_feedback": {"summary": "用户给出主要知识类型与关联目标"},
        "info_node_proposals": [
            {"proposal_id": "p1", "kind": "CONSTRAINT", "content": "主要知识类型是读书笔记与项目复盘。",
             "source_refs": [f"answer:{aid}"], "sensitivity": "NORMAL",
             "task_activation_proposal": "ACTIVATE"},
            {"proposal_id": "p2", "kind": "PREFERENCE", "content": "希望快速找回并串联知识。",
             "source_refs": [f"answer:{aid}"], "sensitivity": "NORMAL",
             "task_activation_proposal": "ACTIVATE"},
            {"proposal_id": "summary-1", "kind": "DERIVED_SUMMARY",
             "content": "用户主要记录读书笔记与项目复盘，希望快速找回并关联知识。",
             "source_refs": [f"answer:{aid}"], "sensitivity": "NORMAL",
             "task_activation_proposal": "ACTIVATE"},
        ],
        "relations": [
            {"from_ref": "proposal:p2", "to_ref": "proposal:p1", "relation": "DEPENDS_ON",
             "support_level": "IMPORTANT", "rationale": "目标依赖知识类型建模"},
        ],
        "premise_checks": [
            {"claim_text": "知识分散在多个工具", "status": "INSUFFICIENT_INFO",
             "source_refs": [f"answer:{aid}"], "explanation": "尚未确认"},
        ],
        "conflict_proposals": [
            {"node_refs": ["proposal:p1", "proposal:p2"], "conflict_kind": "VALUE_TENSION",
             "description": "希望快速找回知识，又希望尽量少手工整理，两者可能存在张力",
             "conditions": "当知识来源持续增加且无法自动分类时",
             "source_refs": [f"answer:{aid}"]},
        ],
        "coverage_update": {"touched_areas": ["知识类型"], "open_questions": ["关联方式"]},
        "candidate_set": {"set_id": "set2", "generation_mode": "brainstorm", "candidates": [
            {"candidate_id": "n1", "text": "希望建立哪类关联？", "angle_tag": "关联方式",
             "why_asked": {"purpose": "p4", "wanted_info": "w4", "helps_with": "h4"},
             "source_refs": [f"answer:{aid}"]},
            {"candidate_id": "n2", "text": "回顾知识时在做什么任务？", "angle_tag": "使用场景",
             "why_asked": {"purpose": "p5", "wanted_info": "w5", "helps_with": "h5"},
             "source_refs": [f"answer:{aid}"]},
            {"candidate_id": "n3", "text": "哪些资料不能自动整理？", "angle_tag": "隐私边界",
             "why_asked": {"purpose": "p6", "wanted_info": "w6", "helps_with": "h6"},
             "source_refs": [f"answer:{aid}"]},
        ]},
        "evidence_refs": [],
    }
    com = analysis.commit_analysis({
        "idempotency_key": "graph-commit-0001", "expected_revision": 4,
        "workspace_id": ws, "task_id": t, "delta": delta,
    })
    cset2 = com["candidate_set"]["candidate_set_id"]
    n1 = com["candidate_set"]["candidates"][0]["candidate_id"]
    sel2 = cands.select_candidates({
        "idempotency_key": "graph-select-0002", "expected_revision": 5, "workspace_id": ws, "task_id": t,
        "candidate_set_id": cset2, "candidate_ids": [n1],
    })
    q2 = sel2["active_question_id"]

    c2 = tasks.create_task({
        "idempotency_key": "graph-create-0002", "expected_revision": 0, "workspace_id": ws,
        "head_question": "梳理标签与分类体系", "opening_mode": "opening_set",
    })
    t2 = c2["task"]["task_id"]
    ini2 = cands.commit_initial_candidates({
        "idempotency_key": "graph-init-0002", "expected_revision": 1, "workspace_id": ws, "task_id": t2,
        "candidates": _initial_candidates(t2, 1),
    })
    c3 = tasks.create_task({
        "idempotency_key": "graph-create-0003", "expected_revision": 0, "workspace_id": ws,
        "head_question": "整理迁移清单",
    })
    t3 = c3["task"]["task_id"]
    return {
        "cfg": cfg, "db": db, "ws": ws, "t": t, "q1": q1, "aid": aid, "q2": q2,
        "t2": t2, "t3": t3, "cset2": cset2,
        "t2_cset": ini2["candidate_set"]["candidate_set_id"],
        "t2_candidates": [x["candidate_id"] for x in ini2["candidate_set"]["candidates"]],
        "auth": auth,
    }


@pytest.fixture()
def graph_env(tmp_path):
    _seed.tmp = tmp_path
    data = _seed()
    app = create_app(data["cfg"])
    with TestClient(app, base_url="http://127.0.0.1:18741") as client:
        yield client, data
    data["db"].close()


def _pair(client, auth):
    code = auth.create_pairing_code()
    r = client.post("/api/v1/auth/pair", json={"code": code["code"]})
    assert r.status_code == 200, r.text
    return r.json()


def _assert_valid_graph(g):
    node_ids = [n["id"] for n in g["nodes"]]
    assert len(node_ids) == len(set(node_ids))
    known = set(node_ids)
    edge_ids = [e["id"] for e in g["edges"]]
    assert len(edge_ids) == len(set(edge_ids))
    for e in g["edges"]:
        assert e["source"] in known and e["target"] in known, e
        assert e["relation"] in g["meta"]["relation_types"], e
        assert e["data"]["basis"] == "persisted"
    # reachability from TaskRoot
    out = {}
    for e in g["edges"]:
        out.setdefault(e["source"], []).append(e["target"])
    root = next(n["id"] for n in g["nodes"] if n["type"] == "TaskRoot")
    seen = {root}
    q = deque([root])
    while q:
        cur = q.popleft()
        for nxt in out.get(cur, []):
            if nxt not in seen:
                seen.add(nxt); q.append(nxt)
    assert seen == known


def test_graph_full_history_invariants_and_privacy(graph_env):
    client, data = graph_env
    _pair(client, data["auth"])
    r = client.get(f"/api/v1/panel/tasks/{data['t']}/graph")
    assert r.status_code == 200, r.text
    g = r.json()
    _assert_valid_graph(g)
    types = {}
    for n in g["nodes"]:
        types[n["type"]] = types.get(n["type"], 0) + 1
    assert types == {"TaskRoot": 1, "CandidateSet": 2, "QuestionCandidate": 6, "Question": 2,
                     "Answer": 1, "Analysis": 1, "InfoNode": 3}
    assert g["task"]["current_question_id"] == data["q2"]
    assert g["task"]["active_candidate_set_id"] is None  # cleared pointer, history still present
    rel_counts = {}
    for e in g["edges"]:
        rel_counts[e["relation"]] = rel_counts.get(e["relation"], 0) + 1
    assert rel_counts["answered_by"] == 1
    assert rel_counts["analyzed_by"] == 1
    assert rel_counts["produced"] == 3
    assert rel_counts["generated_next"] == 1
    assert rel_counts["selected_from"] == 2
    assert rel_counts["contains"] == 1 + 6  # root -> initial set; two sets -> six candidates
    # cleared active pointer did not remove old set/candidates
    cand_nodes = [n for n in g["nodes"] if n["type"] == "QuestionCandidate"]
    assert sum(1 for n in cand_nodes if n["data"]["status"] == "PROPOSED") == 4
    assert sum(1 for n in cand_nodes if n["data"]["selected"]) == 2
    # answer raw text is never exposed by the graph projection
    blob = json.dumps(g, ensure_ascii=False)
    assert "SECRET RAW TEXT" not in blob
    ans = next(n for n in g["nodes"] if n["type"] == "Answer")
    assert ans["data"]["raw_text_hidden"] is True
    assert ans["data"]["content_visibility"] == "HIDDEN_IN_GRAPH"
    # node ids stable across repeated reads (generated_at may differ)
    g2 = client.get(f"/api/v1/panel/tasks/{data['t']}/graph").json()
    assert [n["id"] for n in g2["nodes"]] == [n["id"] for n in g["nodes"]]
    assert [e["id"] for e in g2["edges"]] == [e["id"] for e in g["edges"]]


def test_graph_exposes_premise_checks_and_conflicts(graph_env):
    client, data = graph_env
    _pair(client, data["auth"])
    g = client.get(f"/api/v1/panel/tasks/{data['t']}/graph").json()
    _assert_valid_graph(g)
    ana = next(n for n in g["nodes"] if n["type"] == "Analysis")
    premises = ana["data"]["premise_checks"]
    assert len(premises) == 1
    assert premises[0]["claim_text"] == "知识分散在多个工具"
    assert premises[0]["status"] == "INSUFFICIENT_INFO"
    assert premises[0]["explanation"] == "尚未确认"
    conflicts = ana["data"]["conflicts"]
    assert len(conflicts) == 1
    cf = conflicts[0]
    assert cf["conflict_kind"] == "VALUE_TENSION"
    assert cf["status"] == "OPEN"
    assert cf["description"].startswith("希望快速找回知识")
    assert cf["conditions"] == "当知识来源持续增加且无法自动分类时"
    assert len(cf["node_refs"]) == 2 and all(r.startswith("info_version:") for r in cf["node_refs"])
    # task-level list mirrors the per-analysis list (same persisted row)
    assert [c["conflict_id"] for c in g["conflicts"]] == [cf["conflict_id"]]
    # node_refs resolve to InfoNode versions present in the projection
    version_ids = {n["data"]["version_id"] for n in g["nodes"] if n["type"] == "InfoNode"}
    assert {r.split(":", 1)[1] for r in cf["node_refs"]} <= version_ids


def test_graph_empty_and_partial_tasks(graph_env):
    client, data = graph_env
    _pair(client, data["auth"])
    empty = client.get(f"/api/v1/panel/tasks/{data['t3']}/graph").json()
    assert len(empty["nodes"]) == 1 and empty["nodes"][0]["type"] == "TaskRoot"
    assert empty["edges"] == []
    _assert_valid_graph(empty)
    partial = client.get(f"/api/v1/panel/tasks/{data['t2']}/graph").json()
    _assert_valid_graph(partial)
    types = [n["type"] for n in partial["nodes"]]
    assert types.count("TaskRoot") == 1
    assert types.count("CandidateSet") == 1
    assert types.count("QuestionCandidate") == 3
    assert types.count("Question") == 0
    assert all(e["relation"] != "selected_from" for e in partial["edges"])


def test_graph_requires_auth_and_unknown_task_404(graph_env):
    client, data = graph_env
    assert client.get(f"/api/v1/panel/tasks/{data['t']}/graph").status_code == 401
    _pair(client, data["auth"])
    missing = "task_" + "0" * 32
    assert client.get(f"/api/v1/panel/tasks/{missing}/graph").status_code == 404


def test_graph_updates_after_panel_candidate_selection(graph_env):
    client, data = graph_env
    paired = _pair(client, data["auth"])
    csrf = paired["csrf_token"]
    before = client.get(f"/api/v1/panel/tasks/{data['t2']}/graph").json()
    _assert_valid_graph(before)
    detail = client.get(f"/api/v1/panel/tasks/{data['t2']}").json()
    r = client.post(
        f"/api/v1/panel/tasks/{data['t2']}/select",
        headers={"X-AskMe-CSRF": csrf},
        json={"candidate_set_id": data["t2_cset"], "candidate_ids": [data["t2_candidates"][1]],
              "expected_revision": detail["task"]["revision"]},
    )
    assert r.status_code == 200, r.text
    after = client.get(f"/api/v1/panel/tasks/{data['t2']}/graph").json()
    _assert_valid_graph(after)
    assert after["task"]["revision"] == detail["task"]["revision"] + 1
    q_node = next(n for n in after["nodes"] if n["type"] == "Question")
    assert q_node["data"]["is_current"] is True
    assert after["task"]["current_question_id"] == q_node["ref_id"]
    selected_edges = [e for e in after["edges"] if e["relation"] == "selected_from"]
    assert len(selected_edges) == 1 and selected_edges[0]["target"] == q_node["id"]
    # all three candidates remain visible; selection changes candidate status only
    cands = [n for n in after["nodes"] if n["type"] == "QuestionCandidate"]
    assert len(cands) == 3
    assert sum(1 for n in cands if n["data"]["selected"]) == 1


def test_graph_legacy_info_without_creator_links_through_source_answer(graph_env):
    client, data = graph_env
    _pair(client, data["auth"])
    # simulate legacy rows saved before created_by_analysis_id was populated
    with data["db"].transaction() as conn:
        conn.execute("UPDATE info_node_versions SET created_by_analysis_id=NULL")
        conn.execute("UPDATE task_info_references SET created_by_analysis_id=NULL")
    r = client.get(f"/api/v1/panel/tasks/{data['t']}/graph")
    assert r.status_code == 200, r.text
    g = r.json()
    produced = [e for e in g["edges"] if e["relation"] == "produced"]
    assert len(produced) == 3
    ana = next(n for n in g["nodes"] if n["type"] == "Analysis")
    assert len(ana["data"]["produced_info_node_ids"]) == 3
    info_ids = {n["id"] for n in g["nodes"] if n["type"] == "InfoNode"}
    assert {e["target"] for e in produced} == info_ids
