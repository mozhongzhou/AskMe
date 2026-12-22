import json

import pytest

from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.application.analysis_service import AnalysisService
from askme.application.answers_service import AnswerService
from askme.application.auth_service import AuthService
from askme.application.candidates_service import CandidateService
from askme.application.confirmation_service import ConfirmationService, operation_fingerprint
from askme.application.export_service import ExportService
from askme.application.tasks_service import TaskService
from askme.application.tx import UnitOfWork
from askme.config import PROJECT_ROOT, load_config
from askme.errors import ConfirmationInvalidError, ConfirmationRequiredError, ValidationError


@pytest.fixture()
def env(tmp_path):
    cfg = load_config(env={}, overrides={"storage.data_dir": str(tmp_path / "home")})
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    run_migrations(db, PROJECT_ROOT / "migrations")
    tasks = TaskService(db, cfg)
    cands = CandidateService(db, cfg)
    answers = AnswerService(db, cfg)
    ana = AnalysisService(db, cfg)
    exp = ExportService(db, cfg)
    created = tasks.create_task({
        "idempotency_key": "create", "expected_revision": 0, "head_question": "选 NAS",
    })
    w, t = created["workspace_id"], created["task"]["task_id"]
    cands.commit_initial_candidates({
        "idempotency_key": "init", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "candidates": {
            "schema_version": "1.1", "task_id": t, "based_on_task_revision": 1,
            "candidates": [{
                "candidate_id": "c1", "text": "预算？", "angle_tag": "预算",
                "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
                "source_refs": [],
            }],
        },
    })
    sel = cands.select_candidates({
        "idempotency_key": "sel", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": db.query_one("SELECT id FROM candidate_sets WHERE task_id=?", (t,))["id"],
        "candidate_ids": [db.query_one("SELECT id FROM question_candidates WHERE task_id=?", (t,))["id"]],
    })
    qid = sel["active_question_id"]
    sub = answers.submit_answer({
        "idempotency_key": "ans", "expected_revision": 3, "workspace_id": w, "task_id": t,
        "question_id": qid, "exit_kind": "FREE", "raw_text": "SECRET 原话 3000 元",
    })
    aid = sub["answer"]["answer_id"]
    delta = {
        "schema_version": "1.1", "op_id": "op-export-1", "task_id": t, "answer_id": aid,
        "based_on_task_revision": 4,
        "answer_feedback": {"summary": "预算 3000"},
        "info_node_proposals": [{
            "proposal_id": "p1", "kind": "CONSTRAINT", "content": "用户预算 3000 元",
            "source_refs": [f"answer:{aid}"], "sensitivity": "NORMAL",
            "task_activation_proposal": "ACTIVATE",
        }, {
            "proposal_id": "summary-1", "kind": "DERIVED_SUMMARY",
            "content": "用户说 NAS 预算 3000 元。",
            "source_refs": [f"answer:{aid}"], "sensitivity": "NORMAL",
            "task_activation_proposal": "ACTIVATE",
        }],
        "relations": [], "premise_checks": [], "conflict_proposals": [],
        "coverage_update": {"touched_areas": ["预算"], "open_questions": []},
        "candidate_set": {"generation_mode": "brainstorm", "candidates": [
            {"candidate_id": "n1", "text": "Q1?", "angle_tag": "a",
             "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
             "source_refs": [f"answer:{aid}"]},
            {"candidate_id": "n2", "text": "Q2?", "angle_tag": "a",
             "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
             "source_refs": [f"answer:{aid}"]},
        ]},
        "evidence_refs": [],
    }
    ana.commit_analysis({
        "idempotency_key": "commit", "expected_revision": 4, "workspace_id": w, "task_id": t, "delta": delta,
    })
    yield db, cfg, exp, ConfirmServiceWrap(db), w, t, aid
    db.close()


class ConfirmServiceWrap:
    def __init__(self, db):
        self.svc = ConfirmationService(db)


def _artifact_text(cfg, result):
    art = result["artifact"]
    path = cfg.exports_dir / art["file_name"]
    return path, path.read_text(encoding="utf-8")


def test_markdown_and_json_default_no_raw_quotes(env):
    db, cfg, exp, conf, w, t, aid = env
    md = exp.export_task({
        "idempotency_key": "exp-md", "expected_revision": 5, "workspace_id": w, "task_id": t,
        "format": "markdown", "preset": "conclusion",
    })
    path, text = _artifact_text(cfg, md)
    assert "SECRET 原话" not in text
    assert "用户预算 3000 元" in text
    assert md["artifact"]["include_raw_quotes"] is False
    assert md["artifact"]["task_revision"] == 5
    assert md["artifact"]["sha256"] == __import__("hashlib").sha256(path.read_bytes()).hexdigest()
    assert db.query_one("SELECT revision FROM tasks WHERE id=?", (t,))["revision"] == 5

    js = exp.export_task({
        "idempotency_key": "exp-json", "expected_revision": 5, "workspace_id": w, "task_id": t,
        "format": "json", "preset": "full",
    })
    _, jtext = _artifact_text(cfg, js)
    assert "SECRET 原话" not in jtext
    data = json.loads(jtext)
    assert data["task"]["task_id"] == t
    assert all("raw_text" not in a for a in data["answers"])
    assert data["raw_quotes"] == []
    # replay returns identical artifact, no new file
    replay = exp.export_task({
        "idempotency_key": "exp-md", "expected_revision": 5, "workspace_id": w, "task_id": t,
        "format": "markdown", "preset": "conclusion",
    })
    assert replay == md
    assert len(list(cfg.exports_dir.iterdir())) == 2


def test_raw_quotes_requires_panel_challenge(env):
    db, cfg, exp, conf, w, t, aid = env
    req = {
        "idempotency_key": "exp-raw-1", "expected_revision": 5, "workspace_id": w, "task_id": t,
        "format": "markdown", "preset": "full", "include_raw_quotes": True,
    }
    with pytest.raises(ConfirmationRequiredError):
        exp.export_task(req)
    fp = operation_fingerprint({
        "purpose": "EXPORT_RAW_QUOTES", "task_id": t, "format": "markdown",
        "preset": "full", "include_raw_quotes": True, "task_revision": 5,
    })
    ch = conf.svc.create_challenge(
        workspace_id=w, task_id=t, purpose="EXPORT_RAW_QUOTES", target_type="task", target_id=t,
        operation_fingerprint=fp, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp"},
    )
    # approve via a panel session row
    auth = AuthService(db, cfg.runtime_dir)
    panel = auth.validate_session(auth.pair(auth.create_pairing_code()["code"])["session_token"])
    conf.svc.approve(ch["challenge_id"], session=panel)
    req["confirmation_challenge_id"] = ch["challenge_id"]
    res = exp.export_task(req)
    _, text = _artifact_text(cfg, res)
    assert "SECRET 原话" in text
    assert res["artifact"]["include_raw_quotes"] is True
    # challenge consumed; another request with same challenge fails
    req2 = dict(req, idempotency_key="exp-raw-2", confirmation_challenge_id=ch["challenge_id"])
    with pytest.raises(ConfirmationInvalidError):
        exp.export_task(req2)
    # wrong fingerprint request with new challenge fails
    ch2 = conf.svc.create_challenge(
        workspace_id=w, task_id=t, purpose="EXPORT_RAW_QUOTES", target_type="task", target_id=t,
        operation_fingerprint=fp, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp"},
    )
    conf.svc.approve(ch2["challenge_id"], session=panel)
    with pytest.raises(ConfirmationInvalidError):
        exp.export_task({
            "idempotency_key": "exp-raw-3", "expected_revision": 5, "workspace_id": w, "task_id": t,
            "format": "json", "preset": "full", "include_raw_quotes": True,
            "confirmation_challenge_id": ch2["challenge_id"],
        })
    # panel direct export with raw quotes works without challenge, basis PANEL_SESSION
    res_panel = exp.export_task({
        "idempotency_key": "exp-raw-panel", "expected_revision": 5, "workspace_id": w, "task_id": t,
        "format": "json", "preset": "full", "include_raw_quotes": True,
    }, actor={"actor_type": "PANEL_USER", "source_channel": "panel", "actor_id": panel["session_id"]},
        panel_direct=True)
    _, text = _artifact_text(cfg, res_panel)
    assert "SECRET 原话" in text


def test_export_rejects_unsupported_format_and_stale(env):
    db, cfg, exp, conf, w, t, aid = env
    with pytest.raises(ValidationError):
        exp.export_task({
            "idempotency_key": "bad-fmt", "expected_revision": 5, "workspace_id": w, "task_id": t,
            "format": "html", "preset": "conclusion",
        })
    with pytest.raises(ValidationError):
        exp.export_task({
            "idempotency_key": "bad-preset", "expected_revision": 5, "workspace_id": w, "task_id": t,
            "format": "markdown", "preset": "traceable",
        })
    from askme.errors import StaleRevisionError
    with pytest.raises(StaleRevisionError):
        exp.export_task({
            "idempotency_key": "stale", "expected_revision": 4, "workspace_id": w, "task_id": t,
            "format": "markdown", "preset": "conclusion",
        })

def test_markdown_export_language_parameter_localizes_boilerplate_only(env):
    db, cfg, exp, conf, w, t, aid = env
    en = exp.export_task({
        "idempotency_key": "exp-md-en", "expected_revision": 5, "workspace_id": w, "task_id": t,
        "format": "markdown", "preset": "conclusion", "lang": "en",
    })
    _, text = _artifact_text(cfg, en)
    assert "# AskMe export: 选 NAS" in text
    assert "## Task overview" in text
    assert "## Info nodes" in text
    assert "用户预算 3000 元" in text or "用户说 NAS 预算 3000 元。" in text
    zh = exp.export_task({
        "idempotency_key": "exp-md-zh", "expected_revision": 5, "workspace_id": w, "task_id": t,
        "format": "markdown", "preset": "conclusion", "lang": "zh-CN",
    })
    _, ztext = _artifact_text(cfg, zh)
    assert "# AskMe 导出：选 NAS" in ztext
    assert "## 任务概览" in ztext
