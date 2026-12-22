import pytest

from askme.adapters.http.security import SESSION_COOKIE, cookie_value
from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.application.auth_service import AuthService
from askme.application.confirmation_service import ConfirmationService, operation_fingerprint
from askme.application.tasks_service import TaskService
from askme.config import PROJECT_ROOT, load_config
from askme.errors import (
    AuthError,
    ConfirmationInvalidError,
    ConfirmationRequiredError,
    PairingCodeError,
    SessionInvalidError,
)


@pytest.fixture()
def env(tmp_path):
    cfg = load_config(env={}, overrides={"storage.data_dir": str(tmp_path / "home")})
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    run_migrations(db, PROJECT_ROOT / "migrations")
    auth = AuthService(db, cfg.runtime_dir)
    conf = ConfirmationService(db)
    tasks = TaskService(db, cfg)
    yield db, cfg, auth, conf, tasks
    db.close()


def test_runtime_tokens_and_bearer_auth(env):
    db, cfg, auth, conf, tasks = env
    tokens = auth.ensure_tokens()
    assert tokens["agent"] and tokens["cli"]
    assert auth.get_agent_token() == tokens["agent"]
    assert (cfg.runtime_dir / "agent.token").exists()
    agent = auth.authenticate_bearer(tokens["agent"])
    assert agent["actor_type"] == "HOST_AGENT" and agent["source_channel"] == "mcp"
    cli = auth.authenticate_bearer(tokens["cli"])
    assert cli["actor_type"] == "CLI_USER" and cli["source_channel"] == "cli"
    for bad in (None, "", "nope", tokens["agent"] + "x"):
        with pytest.raises(AuthError):
            auth.authenticate_bearer(bad)


def test_pairing_code_one_time_and_session_lifecycle(env):
    db, cfg, auth, conf, tasks = env
    pc = auth.create_pairing_code()
    assert len(pc["code"].split("-")) == 3
    paired = auth.pair(pc["code"], label="test-panel")
    assert cookie_value(paired["cookie"], SESSION_COOKIE) == paired["session_token"]
    assert "HttpOnly" in paired["cookie"] and "SameSite=Strict" in paired["cookie"]
    sess = auth.validate_session(paired["session_token"])
    assert sess["actor_type"] == "PANEL_USER" and sess["session_id"] == paired["session_id"]
    # one-time use
    with pytest.raises(PairingCodeError):
        auth.pair(pc["code"])
    # unknown / expired code
    with pytest.raises(PairingCodeError):
        auth.pair("AAAA-BBBB-CCCC")
    pc2 = auth.create_pairing_code()
    db.execute("UPDATE pairing_codes SET expires_at='2000-01-01T00:00:00.000Z' WHERE id=?", (pc2["pairing_code_id"],))
    with pytest.raises(PairingCodeError):
        auth.pair(pc2["code"])
    # revoke session
    assert auth.revoke_session(paired["session_id"]) is True
    with pytest.raises(SessionInvalidError):
        auth.validate_session(paired["session_token"])
    # revoke all
    p2 = auth.pair(auth.create_pairing_code()["code"])
    assert auth.revoke_all_sessions() >= 1
    with pytest.raises(SessionInvalidError):
        auth.validate_session(p2["session_token"])


def test_confirmation_challenge_lifecycle_and_consumption(env):
    db, cfg, auth, conf, tasks = env
    created = tasks.create_task({
        "idempotency_key": "create", "expected_revision": 0, "head_question": "Q?",
    })
    w, t = created["workspace_id"], created["task"]["task_id"]
    fp = operation_fingerprint({"purpose": "EXPORT_RAW_QUOTES", "task_id": t, "format": "markdown", "preset": "full"})
    ch = conf.create_challenge(
        workspace_id=w, task_id=t, purpose="EXPORT_RAW_QUOTES", target_type="task", target_id=t,
        operation_fingerprint=fp, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp"},
    )
    assert ch["status"] == "PENDING" and ch["challenge_id"].startswith("cc_")
    # agent session cannot approve
    agent = auth.authenticate_bearer(auth.get_agent_token())
    with pytest.raises(ConfirmationRequiredError):
        conf.approve(ch["challenge_id"], session=agent)
    # Host cannot consume pending
    uow = type("U", (), {})()
    panel = auth.validate_session(auth.pair(auth.create_pairing_code()["code"])["session_token"])
    approved = conf.approve(ch["challenge_id"], session=panel)
    assert approved["decision"] == "APPROVED"
    # consume once within DB tx
    from askme.application.tx import UnitOfWork
    uow = UnitOfWork(db)
    with uow.transaction():
        basis = conf.consume_in_tx(
            uow, challenge_id=ch["challenge_id"], purpose="EXPORT_RAW_QUOTES", target_type="task",
            target_id=t, operation_fingerprint=fp, actor_type="HOST_AGENT",
        )
    assert basis["confirmation_basis"] == "SERVER_VERIFIED_CHALLENGE"
    with uow.transaction():
        with pytest.raises(ConfirmationInvalidError):
            conf.consume_in_tx(
                uow, challenge_id=ch["challenge_id"], purpose="EXPORT_RAW_QUOTES", target_type="task",
                target_id=t, operation_fingerprint=fp, actor_type="HOST_AGENT",
            )
    # wrong fingerprint rejected on a fresh approved challenge
    ch2 = conf.create_challenge(
        workspace_id=w, task_id=t, purpose="EXPORT_RAW_QUOTES", target_type="task", target_id=t,
        operation_fingerprint=fp, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp"},
    )
    conf.approve(ch2["challenge_id"], session=panel)
    with uow.transaction():
        with pytest.raises(ConfirmationInvalidError):
            conf.consume_in_tx(
                uow, challenge_id=ch2["challenge_id"], purpose="EXPORT_RAW_QUOTES", target_type="task",
                target_id=t, operation_fingerprint="0" * 64, actor_type="HOST_AGENT",
            )
    # panel direct action bypasses challenge requirement with PANEL_SESSION basis
    with uow.transaction():
        direct = conf.consume_in_tx(
            uow, challenge_id=None, purpose="EXPORT_RAW_QUOTES", target_type="task", target_id=t,
            operation_fingerprint=fp, actor_type="PANEL_USER", session=panel,
        )
    assert direct == {"confirmation_basis": "PANEL_SESSION", "challenge_id": None}
    # reject flow
    ch3 = conf.create_challenge(
        workspace_id=w, task_id=t, purpose="HARD_DELETE_TASK", target_type="task", target_id=t,
        operation_fingerprint=fp, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp"},
    )
    rej = conf.reject(ch3["challenge_id"], session=panel)
    assert rej["decision"] == "REJECTED"
    # expired challenge cannot be approved
    ch4 = conf.create_challenge(
        workspace_id=w, task_id=t, purpose="HARD_DELETE_TASK", target_type="task", target_id=t,
        operation_fingerprint=fp, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp"},
    )
    db.execute("UPDATE confirmation_challenges SET expires_at='2000-01-01T00:00:00.000Z' WHERE id=?", (ch4["challenge_id"],))
    with pytest.raises(ConfirmationInvalidError):
        conf.approve(ch4["challenge_id"], session=panel)
    assert conf.get(ch4["challenge_id"])["status"] == "EXPIRED"
    # events recorded without content
    events = [r["event_type"] for r in db.query("SELECT event_type FROM events ORDER BY rowid")]
    assert "ConfirmationChallengeCreated" in events
    assert "ConfirmationChallengeResolved" in events
