"""Configuration loading and provisional product settings (ADR-012).

Precedence (Phase 1): task_settings > config.toml > built-in provisional defaults.
Workspace-level settings are deferred to Phase 2 (table lives in 0002_phase2.sql).

Unknown keys or invalid values fail fast with ConfigError; nothing is silently
dropped or coerced.
"""

from __future__ import annotations

import ntpath
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from .errors import ConfigError

_PACKAGE_DIR = Path(__file__).resolve().parent
_REPO_ROOT = Path(__file__).resolve().parents[2]
# Source checkout: runtime data lives at repo root. Installed wheel: bundled under askme/_data.
if (_REPO_ROOT / "schemas").is_dir() and (_REPO_ROOT / "migrations").is_dir():
    PROJECT_ROOT = _REPO_ROOT
elif (_PACKAGE_DIR / "_data").is_dir():
    PROJECT_ROOT = _PACKAGE_DIR / "_data"
else:
    PROJECT_ROOT = _REPO_ROOT

PROVISIONAL_KEYS: tuple[str, ...] = (
    "product.opening.mode",
    "product.opening.opening_set_size",
    "product.candidates.selection_mode",
    "product.candidates.max_select_per_set",
    "product.candidates.brainstorm_min",
    "product.candidates.max_open_questions",
    "product.candidates.brainstorm_max",
    "product.candidates.deliberation_min",
    "product.candidates.deliberation_max",
    "product.candidates.target",
    "product.candidates.set_ttl_days",
    "product.branch.multi_branch_enabled",
    "product.info_node.activation_policy",
    "product.info_node.promotion_requires_extra_confirm",
    "product.info_library.global_defaults_enabled",
    "product.lifecycle.allow_reopen_completed",
    "product.lifecycle.archive_keeps_info_reusable",
    "product.lifecycle.promoted_info_survives_task_delete",
    "policy.enabled",
    "policy.default",
    "export.include_raw_quotes_default",
    "export.include_evidence_default",
    "todos.default_ttl_days",
)

DEFAULTS: dict[str, Any] = {
    "server.host": "127.0.0.1",
    "server.port": 18741,
    "storage.data_dir": "",
    "product.opening.mode": "anchor_then_expand",
    "product.opening.opening_set_size": 3,
    "product.candidates.selection_mode": "multi",
    "product.candidates.max_select_per_set": None,
    "product.candidates.activation_queue_limit": 1,
    "product.candidates.brainstorm_min": 1,
    "product.candidates.max_open_questions": 6,
    "product.candidates.brainstorm_max": 4,
    "product.candidates.deliberation_min": 3,
    "product.candidates.deliberation_max": 4,
    "product.candidates.target": 3,
    "product.candidates.set_ttl_days": 30,
    "product.branch.multi_branch_enabled": True,
    "product.info_node.activation_policy": "recommended",
    "product.info_node.type_policy": {},
    "product.info_node.promotion_requires_extra_confirm": True,
    "product.info_library.global_defaults_enabled": False,
    "product.lifecycle.allow_reopen_completed": False,
    "product.lifecycle.archive_keeps_info_reusable": True,
    "product.lifecycle.promoted_info_survives_task_delete": True,
    "policy.enabled": ["general-balanced"],
    "policy.default": "general-balanced",
    "export.include_raw_quotes_default": False,
    "export.include_evidence_default": True,
    "context.char_budget": 12000,
    "context.learning_strategy_instruction_budget": 1600,
    "context.learning_context_state_budget": 1400,
    "context.max_recent_answer_summaries": 3,
    "context.max_evidence": 5,
    "context.max_recent_events": 5,
    "analysis.max_repair_attempts": 2,
    "todos.default_ttl_days": 7,
    "tools.external_retrieval_enabled": False,
    "idempotency.retention_days": 30,
    "backup.keep_last": 7,
}

ENUMS: dict[str, tuple[str, ...]] = {
    "product.opening.mode": ("anchor_then_expand", "opening_set"),
    "product.candidates.selection_mode": ("single", "multi"),
    "product.info_node.activation_policy": ("confirm_all", "recommended", "type_based"),
}

INT_RANGES: dict[str, tuple[int, int | None]] = {
    "server.port": (1, 65535),
    "product.opening.opening_set_size": (1, 8),
    "product.candidates.activation_queue_limit": (1, 1),
    "product.candidates.brainstorm_min": (1, 8),
    "product.candidates.max_open_questions": (1, 20),
    "product.candidates.brainstorm_max": (1, 8),
    "product.candidates.deliberation_min": (1, 8),
    "product.candidates.deliberation_max": (1, 8),
    "product.candidates.target": (1, 8),
    "product.candidates.set_ttl_days": (0, 3650),
    "context.char_budget": (1000, 200000),
    "context.learning_strategy_instruction_budget": (100, 20000),
    "context.learning_context_state_budget": (100, 20000),
    "context.max_recent_answer_summaries": (0, 20),
    "context.max_evidence": (0, 20),
    "context.max_recent_events": (0, 50),
    "analysis.max_repair_attempts": (0, 10),
    "todos.default_ttl_days": (1, 365),
    "idempotency.retention_days": (0, 3650),
    "backup.keep_last": (1, 100),
}

BOOL_KEYS = {
    "product.branch.multi_branch_enabled",
    "product.info_node.promotion_requires_extra_confirm",
    "product.info_library.global_defaults_enabled",
    "product.lifecycle.allow_reopen_completed",
    "product.lifecycle.archive_keeps_info_reusable",
    "product.lifecycle.promoted_info_survives_task_delete",
    "export.include_raw_quotes_default",
    "export.include_evidence_default",
    "tools.external_retrieval_enabled",
}

STR_KEYS = {
    "server.host",
    "storage.data_dir",
    "policy.default",
}


def _flatten(data: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in data.items():
        full = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, Mapping) and full != "product.info_node.type_policy":
            out.update(_flatten(value, full))
        else:
            out[full] = value
    return out


def validate_value(key: str, value: Any) -> Any:
    if key not in DEFAULTS:
        raise ConfigError(f"unknown config key: {key}", details={"key": key})
    if key in ENUMS:
        if not isinstance(value, str) or value not in ENUMS[key]:
            raise ConfigError(
                f"invalid value for {key}: {value!r}",
                details={"key": key, "allowed": list(ENUMS[key])},
            )
        return value
    if key in BOOL_KEYS:
        if not isinstance(value, bool):
            raise ConfigError(f"{key} must be a boolean", details={"key": key})
        return value
    if key in INT_RANGES:
        lo, hi = INT_RANGES[key]
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"{key} must be an integer", details={"key": key})
        if value < lo or (hi is not None and value > hi):
            raise ConfigError(f"{key} out of range: {value}", details={"key": key})
        return value
    if key == "product.candidates.max_select_per_set":
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > 8:
            raise ConfigError(f"{key} must be null or 1..8", details={"key": key})
        return value
    if key in STR_KEYS:
        if not isinstance(value, str):
            raise ConfigError(f"{key} must be a string", details={"key": key})
        return value
    if key == "product.info_node.type_policy":
        if not isinstance(value, Mapping) or any(
            not isinstance(k, str) or not isinstance(v, str) for k, v in value.items()
        ):
            raise ConfigError(f"{key} must be an object of string values", details={"key": key})
        return dict(value)
    if key == "policy.enabled":
        if (
            not isinstance(value, list)
            or not value
            or any(not isinstance(v, str) or not v for v in value)
        ):
            raise ConfigError(f"{key} must be a non-empty array of strings", details={"key": key})
        return list(value)
    return value


def _cross_validate(values: dict[str, Any]) -> None:
    if values["product.candidates.brainstorm_min"] > values["product.candidates.brainstorm_max"]:
        raise ConfigError("product.candidates.brainstorm_min must be <= brainstorm_max")
    target = values["product.candidates.target"]
    if not (
        values["product.candidates.brainstorm_min"]
        <= target
        <= values["product.candidates.brainstorm_max"]
    ):
        raise ConfigError("product.candidates.target must be within brainstorm min/max")
    if values["policy.default"] not in values["policy.enabled"]:
        raise ConfigError("policy.default must be included in policy.enabled")
    if values["server.host"] not in ("127.0.0.1", "localhost", "::1"):
        raise ConfigError("Phase 1 server.host must be a loopback address")


@dataclass
class Config:
    values: dict[str, Any]
    data_dir: Path
    config_path: Path | None = None
    sources: dict[str, str] = field(default_factory=dict)

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)

    def effective(self, key: str, task_settings: Mapping[str, Any] | None = None) -> Any:
        if task_settings and key in task_settings:
            return validate_value(key, task_settings[key])
        return self.values[key]

    @property
    def host(self) -> str:
        return self.values["server.host"]

    @property
    def port(self) -> int:
        return self.values["server.port"]

    @property
    def db_path(self) -> Path:
        return self.data_dir / "data" / "askme.db"

    @property
    def migrations_dir(self) -> Path:
        return PROJECT_ROOT / "migrations"

    @property
    def schemas_dir(self) -> Path:
        return PROJECT_ROOT / "schemas"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def runtime_dir(self) -> Path:
        return self.data_dir / "runtime"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def attachments_dir(self) -> Path:
        return self.data_dir / "attachments"

    def ensure_dirs(self) -> None:
        for path in (
            self.data_dir, self.data_dir / "data", self.exports_dir,
            self.backups_dir, self.runtime_dir, self.logs_dir, self.attachments_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def provisional_settings(self, task_settings: Mapping[str, Any] | None = None) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key in PROVISIONAL_KEYS:
            out[key] = {"value": self.effective(key, task_settings), "provisional": True}
        return out

    def api_base_url(self) -> str:
        host = self.host
        if host == "::1":
            host = "[::1]"
        return f"http://{host}:{self.port}"


_MSYS_DRIVE_PATH = re.compile(r"^/([A-Za-z])(?:/(.*))?$")


def _is_windows() -> bool:
    return os.name == "nt"


def _msys_drive_path(text: str) -> str | None:
    """Map a Git-Bash/MSYS path (``/c/Users/me``) to a Windows one (``C:/Users/me``)."""
    match = _MSYS_DRIVE_PATH.match(text)
    if match is None:
        return None
    drive, tail = match.group(1), match.group(2)
    return f"{drive.upper()}:/{tail or ''}"


def resolve_data_dir_path(raw: str, *, windows: bool | None = None) -> Path:
    """Parse a data-directory path (``--home``, ``ASKME_HOME``, ``storage.data_dir``).

    Git-Bash/MSYS hands out POSIX-style paths such as ``/c/Users/me/.askme``. On
    Windows that string is a root-relative path without a drive (``\\c\\Users\\me``),
    which ``Path`` silently resolves against the *current drive* — the daemon would
    create its data under ``C:\\c\\Users\\me`` instead of ``C:\\Users\\me``. Convert
    the MSYS form on Windows, and refuse any other drive-less rooted path instead
    of guessing which drive was meant.
    """
    if windows is None:
        windows = _is_windows()
    text = raw.strip()
    if windows:
        converted = _msys_drive_path(text)
        if converted is not None:
            text = converted
        drive, rest = ntpath.splitdrive(text)
        if not drive and rest[:1] in ("\\", "/"):
            raise ConfigError(
                f"data dir path has no drive letter: {raw!r}; "
                "use a Windows path such as C:/Users/<you>/.askme"
            )
    return Path(text).expanduser()


def default_data_dir(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    custom = env.get("ASKME_HOME")
    if custom:
        return resolve_data_dir_path(custom)
    return Path.home() / ".askme"


def load_config(
    path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> Config:
    env = os.environ if env is None else env
    config_path: Path | None = None
    if path:
        config_path = Path(path).expanduser()
    elif env.get("ASKME_CONFIG"):
        config_path = Path(env["ASKME_CONFIG"]).expanduser()
    else:
        candidate = default_data_dir(env) / "config.toml"
        if candidate.exists():
            config_path = candidate

    file_values: dict[str, Any] = {}
    if config_path is not None:
        if not config_path.exists():
            raise ConfigError(f"config file not found: {config_path}")
        try:
            raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
            raise ConfigError(f"invalid TOML: {exc}") from exc
        file_values = _flatten(raw)

    values = dict(DEFAULTS)
    sources = {k: "default" for k in values}
    for key, value in file_values.items():
        values[key] = validate_value(key, value)
        sources[key] = "config"
    if overrides:
        for key, value in overrides.items():
            values[key] = validate_value(key, value)
            sources[key] = "override"

    data_dir_raw = str(values.get("storage.data_dir") or "").strip()
    data_dir = resolve_data_dir_path(data_dir_raw) if data_dir_raw else default_data_dir(env)

    _cross_validate(values)
    return Config(values=values, data_dir=data_dir, config_path=config_path, sources=sources)


def load_config_from_dict(data: Mapping[str, Any]) -> Config:
    return load_config(path=None, env={}, overrides=_flatten(data))


def validate_task_override(key: str, value: Any) -> Any:
    return validate_value(key, value)
