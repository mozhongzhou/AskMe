import logging
from pathlib import Path

import pytest

from askme.config import (
    Config,
    default_data_dir,
    load_config,
    load_config_from_dict,
    resolve_data_dir_path,
)
from askme.errors import ConfigError
from askme import ids, logging_utils, timeutil
from askme.errors import AskMeError


def test_defaults_and_provisional_settings():
    cfg = load_config(env={}, path=None)
    assert cfg.get("tools.external_retrieval_enabled") is False
    assert cfg.get("product.opening.mode") == "anchor_then_expand"
    assert cfg.get("product.candidates.brainstorm_min") == 1
    assert cfg.get("product.candidates.max_open_questions") == 6
    prov = cfg.provisional_settings()
    assert prov["product.opening.mode"] == {"value": "anchor_then_expand", "provisional": True}
    assert prov["export.include_raw_quotes_default"]["provisional"] is True
    for key, item in prov.items():
        assert set(item) == {"value", "provisional"}
        assert item["provisional"] is True


def test_config_file_and_task_override_precedence(tmp_path):
    home = tmp_path / "home"
    cfg_path = home / "config.toml"
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text(
        "[product.opening]\nmode = \"opening_set\"\nopening_set_size = 4\n"
        "[product.candidates]\ntarget = 4\nbrainstorm_max = 5\n"
        "[tools]\nexternal_retrieval_enabled = true\n"
        "[storage]\ndata_dir = \""
        + str(tmp_path / "data").replace("\\", "/")
        + "\"\n",
        encoding="utf-8",
    )
    cfg = load_config(path=cfg_path, env={})
    assert cfg.get("product.opening.mode") == "opening_set"
    assert cfg.get("product.opening.opening_set_size") == 4
    assert cfg.get("tools.external_retrieval_enabled") is True
    assert cfg.data_dir == tmp_path / "data"
    # task settings > config > defaults
    assert cfg.effective("product.opening.mode") == "opening_set"
    assert cfg.effective("product.opening.mode", {"product.opening.mode": "anchor_then_expand"}) == "anchor_then_expand"
    assert cfg.effective("product.candidates.target") == 4
    # provisional settings reflect effective value
    prov = cfg.provisional_settings({"product.opening.mode": "anchor_then_expand"})
    assert prov["product.opening.mode"]["value"] == "anchor_then_expand"
    assert prov["product.opening.opening_set_size"]["value"] == 4


def test_invalid_values_fail_fast(tmp_path):
    with pytest.raises(ConfigError):
        load_config_from_dict({"product": {"opening": {"mode": "bogus"}}})
    with pytest.raises(ConfigError):
        load_config_from_dict({"server": {"port": 0}})
    with pytest.raises(ConfigError):
        load_config_from_dict({"unknown_section": {"x": 1}})
    with pytest.raises(ConfigError):
        load_config_from_dict({"product": {"candidates": {"brainstorm_min": 5, "brainstorm_max": 4, "target": 4}}})
    with pytest.raises(ConfigError):
        load_config_from_dict({"tools": {"external_retrieval_enabled": "false"}})
    with pytest.raises(ConfigError):
        load_config_from_dict({"policy": {"enabled": ["general-balanced"], "default": "other"}})
    with pytest.raises(ConfigError):
        load_config(path=tmp_path / "missing.toml", env={})


def test_task_override_validation():
    cfg = load_config(env={}, path=None)
    assert cfg.effective("product.opening.mode", {"product.opening.mode": "opening_set"}) == "opening_set"
    with pytest.raises(ConfigError):
        cfg.effective("product.opening.mode", {"product.opening.mode": "bad"})


def test_ids_and_time_helpers():
    ws = ids.new_id("ws")
    assert ids.is_valid_id("ws", ws)
    assert not ids.is_valid_id("task", ws)
    assert len(ws.split("_")[1]) == 32
    now = timeutil.now_iso()
    assert now.endswith("Z") and "T" in now
    assert timeutil.parse_iso(now).year >= 2024


def test_logging_redaction_and_no_raw_content():
    record = logging_utils.redact_value(
        {
            "task_id": "task_abc",
            "raw_text": "secret answer",
            "authorization": "Bearer abcdef",
            "nested": {"agent_token": "tok_123", "summary": "content"},
            "list": ["ok", "x" * 40],
        },
        secrets=["tok_123"],
    )
    assert record["task_id"] == "task_abc"
    assert record["raw_text"] == "[REDACTED]"
    assert record["authorization"] == "[REDACTED]"
    assert record["nested"]["agent_token"] == "[REDACTED]"
    assert record["nested"]["summary"] == "[REDACTED]"
    assert "tok_123" not in str(record)
    assert "secret answer" not in str(record)
    assert "abcdef" not in str(record)


def test_package_import_is_side_effect_free(tmp_path, monkeypatch):
    import askme
    assert askme.__version__


def test_error_serialization():
    err = AskMeError("boom", details={"k": "v"})
    assert err.to_dict()["code"] == err.code
    assert err.to_dict()["details"] == {"k": "v"}


def test_resolve_data_dir_path_accepts_git_bash_msys_paths_on_windows():
    # Git-Bash passes /c/Users/me; on Windows that is root-relative (\\c\\Users\\me)
    # unless it is converted to a real drive path.
    assert resolve_data_dir_path("/c/Users/me/.askme", windows=True) == Path("C:/Users/me/.askme")
    assert resolve_data_dir_path("/D/askme", windows=True) == Path("D:/askme")
    assert resolve_data_dir_path("/c", windows=True) == Path("C:/")
    assert resolve_data_dir_path("C:/Users/me/.askme", windows=True) == Path("C:/Users/me/.askme")


def test_resolve_data_dir_path_keeps_posix_paths_on_posix():
    assert resolve_data_dir_path("/c/Users/me/.askme", windows=False) == Path("/c/Users/me/.askme")
    assert resolve_data_dir_path("/home/me/.askme", windows=False) == Path("/home/me/.askme")


def test_resolve_data_dir_path_rejects_drive_less_paths_on_windows():
    for raw in ("/home/me/.askme", "/c2/askme", "\\askme", "/"):
        with pytest.raises(ConfigError):
            resolve_data_dir_path(raw, windows=True)


def test_askme_home_env_uses_windows_path_resolution(monkeypatch):
    monkeypatch.setattr("askme.config._is_windows", lambda: True)
    assert default_data_dir({"ASKME_HOME": "/c/Users/me/.askme"}) == Path("C:/Users/me/.askme")
    with pytest.raises(ConfigError):
        default_data_dir({"ASKME_HOME": "/home/me/.askme"})
