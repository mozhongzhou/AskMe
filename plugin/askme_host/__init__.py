"""AskMe Host Bridge plugin (B5/B9): one-time connect, keyed poller and turn guard.

Turn guard policy (P2-04 §8.4):
- marks AskMe-bound turns by (session_id, turn_id), never whole sessions;
- pre_llm_call marks AskMe envelopes / explicit AskMe intent;
- pre_tool_call retro-marks on the first skill_view(askme) or mcp__askme__* signal,
  then allows only the AskMe-bound allowlist and explicitly blocks everything else;
- post_llm_call and on_session_end clear the turn marker (legacy session-end clears all).

Security invariants:
- reads the existing AskMe agent token from AskMe Home at runtime, in memory only;
- never copies/writes tokens, cookies, or session keys into Hermes config or logs;
- only injects into the exact durable session_key captured by /askme;
- no keyless/random session fallback.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

logger = logging.getLogger("askme.host_plugin")

PLUGIN_NAME = "askme-host"
PLUGIN_VERSION = "0.5.32"
POLL_INTERVAL_SECONDS = 2.0
STALE_AFTER_INJECT_FALSE = 2
_TURN_GUARD_LOCK = threading.Lock()
_DAEMON_START_LOCK = threading.Lock()
_PANEL_LOCKS_LOCK = threading.RLock()
_PARALLEL_DISPATCHERS: dict[str, Any] = {}
PANEL_MODE_TTL_SECONDS = 20.0
PARALLEL_SIBLINGS = int(os.environ.get("ASKME_PARALLEL_SIBLINGS", "2") or "2")
MAX_WORKERS = int(os.environ.get("ASKME_MAX_WORKERS", "3") or "3")
_WAKE_PREFIX = "[askme wake]"

ALLOWED_ASKME_TOOLS = frozenset({
    "skill_view", "skills_list", "tool_search", "tool_describe", "clarify",
    "desktop_preview", "tool_call",
})
# During AskMe Work Item turns the host Agent may need its own read-only context:
# files, memory recall, web lookup. Keep writes/shell/outbound actions blocked.
ASKME_HOST_READ_TOOLS = frozenset({
    "read_file", "search_files", "web_search", "web_extract", "vision_analyze",
    "hindsight_recall", "hindsight_reflect",
})


def _extra_host_read_tools() -> set[str]:
    raw = os.environ.get("ASKME_HOST_TOOLS", "")
    return {x.strip() for x in raw.split(",") if x.strip()}


def _host_read_tool_allowed(name: str) -> bool:
    if name in ASKME_HOST_READ_TOOLS or name in _extra_host_read_tools():
        return True
    if name.startswith("mcp__hindsight__"):
        leaf = name.rsplit("__", 1)[-1].lower()
        return any(tok in leaf for tok in ("recall", "search", "reflect", "query", "get", "list", "read", "status"))
    return False
ASKME_READ_TOOLS = frozenset({
    "skill_view", "skills_list",
    "mcp__askme__askme_list_workspaces", "mcp__askme__askme_list_tasks",
    "mcp__askme__askme_get_task", "mcp__askme__askme_get_turn_context",
    "mcp__askme__askme_get_result_context",
})
# Only the commit tool matching the current Work Item kind may mutate AskMe state.
ASKME_COMMIT_TOOLS_BY_KIND = {
    "OPENING": frozenset({"mcp__askme__askme_commit_initial_candidates"}),
    "ANALYSIS": frozenset({"mcp__askme__askme_commit_analysis"}),
    "RESULT": frozenset({"mcp__askme__askme_commit_result"}),
}
# Tools a parallel AskMe worker subagent may use; everything else is blocked.
ASKME_WORKER_TOOLS = frozenset({
    "mcp__askme__askme_get_turn_context",
    "mcp__askme__askme_commit_initial_candidates",
    "mcp__askme__askme_commit_analysis",
    "mcp__askme__askme_commit_result",
    "mcp__askme__askme_abandon_analysis",
})
_ASKME_WORKER_MARKER = "worker_marker: ASKME_PARALLEL_WORKER"
_ASKME_WORKER_CONTEXT: contextvars.ContextVar[str] = contextvars.ContextVar("askme_parallel_worker_wi", default="")
_ASKME_WORKER_SESSIONS: set[str] = set()
_ASKME_WORKER_LOCK = threading.RLock()

_PANEL_READONLY_MESSAGE = (
    "当前是 AskMe 面板模式（会话只读）：外部文件、命令、记忆写入和其他改动一律禁止。"
    "工具 {tool} 已被边界拦截；AskMe 数据只能由面板用户操作，或由当前 Work Item 对应的专属提交工具写入。"
)
_ASKME_ENVELOPE_PREFIX = "[askme work item]"
# Exact full-message command only: chat that merely mentions AskMe is never treated as a command.
_ASKME_SLASH_OPEN_RE = re.compile(r"^\s*/askme\s*$", re.IGNORECASE)
_ASKME_SLASH_EXIT_RE = re.compile(r"^\s*/askme-exit\s*$", re.IGNORECASE)
_BLOCK_MESSAGE = "当前是 AskMe 访谈回合，请使用 AskMe MCP 工具或 Panel；工具 {tool} 已被工作台边界拦截。"
_ENVELOPE_FOOTER = (
    "请先调用 skill_view(name='askme') 读取提交规则，再读取 AskMe Context 处理这个工作项。\n"
    "AskMe MCP 工具若不在当前工具列表里，请先用 tool_search 找到精确工具名，再用 tool_call 调用（例如 askme_get_turn_context、askme_commit_analysis）。\n"
    "不要把此消息当作用户回答。\n"
    "不要提交 Answer。\n"
    "只有在完成分析后，才提交 AnalysisDelta。"
)
_OPENING_ENVELOPE_FOOTER = (
    "请先调用 skill_view(name='askme') 读取提交规则，再调用 askme_get_turn_context(purpose=\"work_item\", work_item_id=...) 读取任务、默认追问方式与 opening 指令。\n"
    "AskMe MCP 工具若不在当前工具列表里，请先用 tool_search 找到精确工具名，再用 tool_call 调用。\n"
    "不要把此消息当作用户回答。\n"
    "不要提交 Answer 或 AnalysisDelta。\n"
    "只有在生成首批问题后，才调用 askme_commit_initial_candidates（带上 work_item_id）。"
)
_MEMORY_STATE: dict[str, Any] = {}
_THREADS: dict[int, threading.Event] = {}


class PluginHTTPError(Exception):
    def __init__(self, message: str, *, status: int | None = None, code: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


# Plugin state must not use ctx.state: Hermes' PluginState.data_dir resolves the
# ambient HERMES_HOME at call time, which differs between the gateway poller thread
# and pre_llm_call/plugin-created threads. We keep a single profile-keyed JSON file
# under AskMe's own runtime directory with a cross-thread + cross-process lock.
_PLUGIN_STATE_THREAD_LOCK = threading.RLock()


def _plugin_state_path(ctx: Any) -> Path:
    try:
        key = _profile_home_hash(ctx)[:16]
    except Exception:
        key = "default"
    return _askme_home(ctx) / "runtime" / f"plugin_state_{key}.json"


class _PluginStateFileLock:
    def __init__(self, path: Path) -> None:
        self._path = path

    def __enter__(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = open(self._path, "a+b")
        _PLUGIN_STATE_THREAD_LOCK.acquire()
        try:
            if os.name == "nt":  # pragma: no cover - Windows
                import msvcrt
                if self._handle.seek(0, os.SEEK_END) == 0:
                    self._handle.write(b"\0")
                    self._handle.flush()
                self._handle.seek(0)
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX)
        except Exception:
            pass

    def __exit__(self, *exc: Any) -> None:
        try:
            if os.name == "nt":  # pragma: no cover - Windows
                import msvcrt
                try:
                    self._handle.seek(0)
                    msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
                except Exception:
                    pass
            else:
                import fcntl
                try:
                    fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
                except Exception:
                    pass
            try:
                self._handle.close()
            except Exception:
                pass
        finally:
            _PLUGIN_STATE_THREAD_LOCK.release()


def _plugin_state_lock(ctx: Any) -> _PluginStateFileLock:
    path = _plugin_state_path(ctx)
    return _PluginStateFileLock(path.with_name(f".{path.name}.lock"))


def _read_plugin_state(ctx: Any) -> dict[str, Any]:
    path = _plugin_state_path(ctx)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_plugin_state(ctx: Any, data: dict[str, Any]) -> None:
    path = _plugin_state_path(ctx)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def _state_get(ctx: Any, key: str, default: Any = None) -> Any:
    with _plugin_state_lock(ctx):
        return _read_plugin_state(ctx).get(key, default)


def _state_set(ctx: Any, key: str, value: Any) -> None:
    with _plugin_state_lock(ctx):
        data = _read_plugin_state(ctx)
        data[key] = value
        _write_plugin_state(ctx, data)


def _askme_home(ctx: Any) -> Path:
    configured = os.environ.get("ASKME_HOME")
    if not configured and hasattr(ctx, "get_config"):
        try:
            configured = ctx.get_config("askme_home", None)
        except Exception:
            configured = None
    return Path(configured).expanduser() if configured else (Path.home() / ".askme")


def _base_url(ctx: Any) -> str:
    configured = os.environ.get("ASKME_BASE_URL")
    if not configured and hasattr(ctx, "get_config"):
        try:
            configured = ctx.get_config("base_url", None)
        except Exception:
            configured = None
    if not configured:
        try:
            import tomllib
            cfg_path = _askme_home(ctx) / "config.toml"
            if cfg_path.exists():
                data = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
                server = data.get("server") if isinstance(data, dict) else None
                if isinstance(server, dict) and server.get("port"):
                    host = str(server.get("host") or "127.0.0.1")
                    configured = f"http://{host}:{int(server['port'])}"
        except Exception:
            configured = None
    return (configured or "http://127.0.0.1:18741").rstrip("/")


def _agent_token(ctx: Any) -> str:
    token_path = _askme_home(ctx) / "runtime" / "agent.token"
    try:
        return token_path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _profile_home_hash(ctx: Any) -> str:
    override = os.environ.get("ASKME_PROFILE_HOME_HASH")
    if override:
        return override
    profile_home = None
    # The plugin lives at <profile_home>/plugins/askme-host/__init__.py.
    # Resolve from the file location: unlike ctx.state.data_dir this does not
    # change between the command-handler thread and the poller thread.
    try:
        plugin_file = Path(__file__).resolve()
        if len(plugin_file.parents) >= 3 and plugin_file.parents[1].name == "plugins":
            profile_home = plugin_file.parents[2]
    except Exception:
        profile_home = None
    if profile_home is None:
        state = getattr(ctx, "state", None)
        data_dir = getattr(state, "data_dir", None) if state is not None else None
        if data_dir:
            try:
                profile_home = Path(data_dir).resolve().parents[1]
            except Exception:
                profile_home = None
    if profile_home is None:
        env_home = os.environ.get("HERMES_HOME")
        profile_home = Path(env_home).expanduser() if env_home else (Path.home() / ".hermes")
    return hashlib.sha256(str(profile_home.resolve()).encode("utf-8")).hexdigest()


def _profile_name(ctx: Any) -> str:
    # ctx.profile_name is a property derived from ambient HERMES_HOME, which differs
    # between the command handler and the poller thread. Prefer the plugin's own
    # profile directory (<root>/profiles/<name>/plugins/askme-host/__init__.py).
    try:
        plugin_file = Path(__file__).resolve()
        if len(plugin_file.parents) >= 3 and plugin_file.parents[1].name == "plugins":
            profile_home = plugin_file.parents[2]
            if profile_home.parent.name == "profiles":
                return profile_home.name
            return "default"
    except Exception:
        pass
    return str(getattr(ctx, "profile_name", "") or os.environ.get("HERMES_PROFILE") or "default")


def _host_kind(ctx: Any) -> str:
    """Classify the Hermes host process so one profile's pollers don't steal bindings.

    A classic standalone CLI has manager._cli_ref and its inject_message short path
    ignores session_key; it must only poll bindings it created. Gateway/Desktop/TUI
    host processes are tagged gateway.
    """
    try:
        manager = getattr(ctx, "_manager", None)
        if getattr(manager, "_cli_ref", None) is not None:
            return "cli"
    except Exception:
        pass
    return "gateway"


def _injector_ready(ctx: Any) -> bool:
    """False during Gateway startup before the message injector is installed.

    Hermes gateway.run_startup discovers plugins before installing its message
    injector; polling at that point must skip delivery rather than treating the
    binding as dead. Unknown fake/CLI contexts default to ready so tests and
    standalone CLI behavior are unchanged.
    """
    try:
        manager = getattr(ctx, "_manager", None)
        if manager is None:
            return True
        if getattr(manager, "_cli_ref", None) is not None:
            return True
        flags = []
        for name in ("has_gateway_message_injector", "has_tui_message_injector"):
            if hasattr(manager, name):
                try:
                    flags.append(bool(getattr(manager, name)))
                except Exception:
                    flags.append(False)
        if not flags:
            return True
        return any(flags)
    except Exception:
        return False


def _gateway_injection_allowed(ctx: Any) -> tuple[bool, str]:
    """Check Hermes' gateway injection permission for non-CLI hosts.

    CLI short path bypasses the permission gate; Gateway/Desktop requires
    plugins.entries.askme-host.allow_gateway_injection: true. Unknown context
    fails closed (no binding)."""
    try:
        manager = getattr(ctx, "_manager", None)
        if getattr(manager, "_cli_ref", None) is not None:
            return True, "cli"
    except Exception:
        pass
    allowed = getattr(ctx, "_gateway_injection_allowed", None)
    if not callable(allowed):
        return False, "unknown"
    try:
        return bool(allowed()), "gateway"
    except Exception:
        return False, "unknown"


def _request_json(
    method: str,
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    token: str = "",
    timeout: float = 8.0,
) -> dict[str, Any]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        code = None
        message = f"HTTP {exc.code}"
        try:
            body = json.loads(exc.read().decode("utf-8"))
            if isinstance(body, dict):
                err = body.get("error") if isinstance(body.get("error"), dict) else body
                code = err.get("code") if isinstance(err, dict) else None
                message = err.get("message") if isinstance(err, dict) and err.get("message") else message
        except Exception:
            pass
        raise PluginHTTPError(message, status=exc.code, code=code) from exc
    except Exception as exc:
        raise PluginHTTPError(f"request failed: {type(exc).__name__}") from exc


def _bindings(ctx: Any) -> list[dict[str, Any]]:
    value = _state_get(ctx, "bindings", [])
    return [b for b in value if isinstance(b, dict)] if isinstance(value, list) else []


def _save_bindings(ctx: Any, bindings: list[dict[str, Any]]) -> None:
    _state_set(ctx, "bindings", bindings)


def _remember_binding(ctx: Any, binding: dict[str, Any]) -> None:
    bindings = [b for b in _bindings(ctx) if b.get("binding_id") != binding["binding_id"]]
    bindings.append(binding)
    _save_bindings(ctx, bindings)


def _forget_binding(ctx: Any, binding_id: str) -> None:
    _save_bindings(ctx, [b for b in _bindings(ctx) if b.get("binding_id") != binding_id])
    fails = _state_get(ctx, "inject_false_counts", {})
    if isinstance(fails, dict) and binding_id in fails:
        fails.pop(binding_id, None)
        _state_set(ctx, "inject_false_counts", fails)


def build_envelope(*, event_id: str, workspace_id: str, work_item: dict[str, Any]) -> str:
    def _val(key: str) -> str:
        value = work_item.get(key)
        return "" if value is None else str(value)

    lines = [
        "[AskMe Work Item]",
        f"event_id: {event_id}",
        f"kind: {_val('kind')}",
        f"workspace_id: {workspace_id}",
        f"task_id: {_val('task_id')}",
        f"branch_id: {_val('branch_id')}",
        f"work_item_id: {_val('work_item_id') or _val('id')}",
        f"answer_id: {_val('answer_id')}",
        f"analysis_id: {_val('analysis_id')}",
        f"result_request_id: {_val('result_request_id')}",
        f"base_branch_revision: {_val('base_branch_revision')}",
        f"base_graph_revision: {_val('base_graph_revision')}",
        f"base_task_revision: {_val('base_task_revision')}",
        "",
        (_OPENING_ENVELOPE_FOOTER if _val("kind") == "OPENING" else _ENVELOPE_FOOTER),
    ]
    return "\n".join(lines)


def _hook_session_key() -> str:
    """Durable session route for the running Hermes turn (never guessed)."""
    try:
        from hermes_cli.plugin_session import session_key as _ps_session_key
        sk = _ps_session_key()
        if sk:
            return str(sk)
    except Exception:
        pass
    try:
        from gateway.session_context import get_session_env
        sk = get_session_env("HERMES_SESSION_KEY", "")
        if sk:
            return str(sk)
    except Exception:
        pass
    return str(os.environ.get("HERMES_SESSION_KEY") or "")


def announce_auto_connect(ctx: Any, *, session_id: str = "", turn_id: str = "",
                          session_key: str = "", request_fn: Any = None) -> bool:
    """Register a short-lived offer so the Panel can bind a task without a code.

    Called just before Hermes invokes askme_get_panel_launch. The Panel stores
    the launching session identity on its launch ticket; whichever task the user
    then picks (new or existing) is automatically bound to this real session.
    """
    try:
        sk = str(session_key or _hook_session_key() or "")
        if not sk:
            logger.info("askme auto-connect skipped: no durable session_key in hook context")
            return False
        inject_allowed, host_kind = _gateway_injection_allowed(ctx)
        if not inject_allowed:
            logger.info("askme auto-connect skipped: gateway injection not allowed")
            return False
        try:
            surface = ctx.session_surface() if hasattr(ctx, "session_surface") else ""
        except Exception:
            surface = ""
        surface = str(surface or "local")
        if surface not in ("local", "desktop", "tui", "cli", "api", "messaging"):
            surface = "local"
        token = _agent_token(ctx)
        if not token:
            return False
        payload = {
            "profile_name": _profile_name(ctx),
            "profile_home_hash": _profile_home_hash(ctx),
            "session_key": sk,
            "session_id": session_id or None,
            "surface": surface,
            "host_kind": host_kind,
            "ttl_seconds": 900,
        }
        request = request_fn or _request_json
        resp = request(
            "POST", f"{_base_url(ctx)}/internal/host/auto-connect-offers",
            payload=payload, token=token, timeout=3.0,
        )
        ok = bool(isinstance(resp, dict) and resp.get("offer_id"))
        logger.info("askme auto-connect offer created=%s host_kind=%s", ok, host_kind)
        return ok
    except Exception as exc:
        logger.info("askme auto-connect announcement failed: %s", type(exc).__name__)
        return False


def _askme_health(base: str) -> bool:
    try:
        req = urllib.request.Request(base.rstrip("/") + "/healthz", headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=0.8) as resp:
            return resp.status == 200
    except Exception:
        return False


def _askme_repo_dir(ctx: Any) -> Path | None:
    configured = os.environ.get("ASKME_REPO_DIR")
    if not configured and hasattr(ctx, "get_config"):
        try:
            configured = ctx.get_config("repo_dir", None)
        except Exception:
            configured = None
    candidates: list[Any] = [
        configured,
        os.environ.get("ASKME_REPO_DIR"),
        str(Path.cwd()),
        str(Path.home() / "Coding" / "AskMe"),
        str(Path.home() / "AskMe"),
    ]
    # Windows drive-root layouts (e.g. C:\Coding\AskMe) when gateway cwd is elsewhere.
    try:
        candidates.append(str(Path(Path.cwd().anchor) / "Coding" / "AskMe"))
    except Exception:
        pass
    # Walk up from cwd and known config locations looking for src/askme.
    for base in (Path.cwd(), *Path.cwd().parents):
        candidates.append(str(base))
        candidates.append(str(base / "Coding" / "AskMe"))
    if configured:
        try:
            candidates.extend(str(p) for p in Path(configured).resolve().parents)
        except Exception:
            pass
    seen = set()
    for item in candidates:
        if not item:
            continue
        try:
            p = Path(item).expanduser()
        except Exception:
            continue
        key = str(p)
        if key in seen:
            continue
        seen.add(key)
        if (p / "src" / "askme").is_dir() and (p / ".venv").is_dir():
            return p
    logger.info("askme backend start failed: repo dir not found (cwd=%s)", Path.cwd())
    return None


def _askme_python(repo: Path) -> Path | None:
    for rel in ("Scripts/python.exe", "bin/python", "bin/python3"):
        candidate = repo / ".venv" / rel
        if candidate.exists():
            return candidate
    return None


def _ensure_askme_daemon(ctx: Any) -> bool:
    """Start the standalone AskMe backend if it is not healthy (no LLM/tool calls)."""
    base = _base_url(ctx)
    if _askme_health(base):
        return True
    with _DAEMON_START_LOCK:
        if _askme_health(base):
            return True
        return _start_askme_daemon(ctx, base)


def _start_askme_daemon(ctx: Any, base: str, *, wait_seconds: float = 15.0) -> bool:
    repo = _askme_repo_dir(ctx)
    if repo is None:
        logger.info("askme backend start failed: repo dir not found")
        return False
    python = _askme_python(repo)
    if python is None:
        logger.info("askme backend start failed: repo venv python not found")
        return False
    # Health check already failed; a leftover lock may hold a recycled PID from an
    # unrelated Windows process, so clear it before spawning the daemon.
    try:
        lock = _askme_home(ctx) / "runtime" / "daemon.lock"
        if lock.exists():
            lock.unlink()
    except OSError:
        pass
    env = dict(os.environ)
    env["ASKME_HOME"] = str(_askme_home(ctx))
    env["PYTHONUTF8"] = "1"
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        subprocess.Popen(
            [str(python), "-m", "askme.cli", "--home", str(_askme_home(ctx)), "serve"],
            cwd=str(repo), env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=flags, close_fds=True,
        )
    except Exception as exc:
        logger.info("askme backend start error: %s", type(exc).__name__)
        return False
    deadline = time.time() + float(wait_seconds)
    while time.time() < deadline:
        if _askme_health(base):
            return True
        time.sleep(0.25)
    return False


def _wake_disconnected_askme_mcp(*, timeout: float = 8.0) -> list[str]:
    """Reconnect MCP servers parked after gateway started while the AskMe daemon was down."""
    try:
        from tools.mcp.runtime import wake_disconnected_mcp_servers
        woke = wake_disconnected_mcp_servers(timeout=timeout)
        if woke:
            logger.info("askme woke disconnected MCP servers: %s", ",".join(str(x) for x in woke))
        return [str(x) for x in (woke or [])]
    except Exception as exc:
        logger.info("askme MCP wake skipped: %s", type(exc).__name__)
        return []


def _register_daemon_preflight(ctx: Any) -> None:
    """Bring the AskMe daemon up before Hermes connects MCP servers at gateway startup."""
    if os.environ.get("ASKME_DISABLE_POLLER") == "1":
        return
    token = _agent_token(ctx)
    if not token:
        return  # AskMe not initialized for this profile; nothing to preflight
    try:
        ok = _ensure_askme_daemon(ctx)
        if ok:
            # MCP connection happens right after plugin registration; waking here is a no-op
            # when there is nothing parked and heals a previous parked state.
            _wake_disconnected_askme_mcp(timeout=6.0)
        logger.info("askme startup preflight daemon_ok=%s", ok)
    except Exception as exc:
        logger.info("askme startup preflight failed: %s", type(exc).__name__)


def open_askme_panel(ctx: Any, *, session_id: str = "", turn_id: str = "",
                     session_key: str = "", request_fn: Any = None) -> tuple[bool, str]:
    """Start backend if needed, register auto-connect, open the standalone Panel in system browser."""
    base = _base_url(ctx)
    if not _ensure_askme_daemon(ctx):
        return False, "AskMe 后端未运行且无法自动启动（请确认 AskMe 项目与 .venv 存在）"
    _wake_disconnected_askme_mcp(timeout=6.0)
    token = _agent_token(ctx)
    if not token:
        return False, "找不到 AskMe runtime agent token"
    try:
        announce_auto_connect(
            ctx, session_id=session_id, turn_id=turn_id, session_key=session_key,
            request_fn=request_fn,
        )
    except Exception:
        pass
    request = request_fn or _request_json
    try:
        resp = request(
            "POST", f"{base}/internal/panel/open", payload={}, token=token, timeout=15.0,
        )
    except Exception as exc:
        return False, f"请求打开面板失败：{type(exc).__name__}"
    if not isinstance(resp, dict) or not resp.get("launch_url"):
        return False, "AskMe 后端没有返回启动链接"
    if resp.get("opened") is False:
        return False, f"浏览器未能自动打开，请手动访问 {base}/"
    return True, base.rstrip("/") + "/"


def _sync_profile_bindings(ctx: Any, request: Any, base: str, token: str) -> None:
    """Pick up bindings created by Panel auto-connect (same profile/home/host_kind)."""
    now = time.time()
    try:
        last = float(_state_get(ctx, "last_binding_sync_ts", 0) or 0)
    except Exception:
        last = 0.0
    if now - last < 6.0:
        return
    _state_set(ctx, "last_binding_sync_ts", now)
    try:
        resp = request(
            "GET",
            f"{base}/internal/host/bindings?profile_name={urllib.parse.quote(_profile_name(ctx))}"
            f"&profile_home_hash={_profile_home_hash(ctx)}&host_kind={_host_kind(ctx)}",
            payload=None, token=token,
        )
    except Exception as exc:
        logger.info("askme binding sync failed: %s", type(exc).__name__)
        return
    items = resp.get("bindings") if isinstance(resp, dict) else None
    if not isinstance(items, list):
        return
    if items:
        logger.info("askme binding sync found=%d", len(items))
    existing_by_id = {str(x.get("binding_id")): x for x in _bindings(ctx) if isinstance(x, dict)}
    for b in items:
        if not isinstance(b, dict) or not b.get("binding_id") or not b.get("session_key"):
            continue
        if b.get("host_kind") != _host_kind(ctx):
            continue
        existing = existing_by_id.get(str(b["binding_id"])) or {}
        _remember_binding(ctx, {
            "binding_id": b["binding_id"],
            "task_id": b.get("task_id"),
            "workspace_id": b.get("workspace_id"),
            "binding_epoch": int(b.get("binding_epoch") or 1),
            "session_key": b["session_key"],
            "session_id": b.get("session_id") or existing.get("session_id") or "",
            "profile_name": b.get("profile_name") or _profile_name(ctx),
            "profile_home_hash": b.get("profile_home_hash") or _profile_home_hash(ctx),
            "surface": b.get("surface") or "local",
            "host_kind": b.get("host_kind") or _host_kind(ctx),
        })


def _askme_connect(
    ctx: Any,
    code: str,
    *,
    request_fn: Any = None,
    session_key: str = "",
    session_id: str = "",
    platform: str = "",
    source: Any = None,
) -> str:
    raw_code = (code or "").strip().split(maxsplit=1)[0] if (code or "").strip() else ""
    if not raw_code:
        return "缺少一次性连接码；正常流程请直接使用 /askme 自动连接。"
    if not session_key:
        # The slash handler receives session_key from Hermes; never guess another.
        return "AskMe 连接失败：Hermes 未提供 durable session_key，未创建绑定。"
    profile_name = _profile_name(ctx)
    try:
        surface = ctx.session_surface() if hasattr(ctx, "session_surface") else None
    except Exception:
        surface = None
    if not surface:
        return "AskMe 连接失败：无法确定当前 Hermes surface，未创建绑定。"
    inject_allowed, host_kind = _gateway_injection_allowed(ctx)
    if not inject_allowed:
        return (
            "AskMe 连接失败：Hermes Gateway 尚未允许注入。"
            "请在 Hermes config 设置 plugins.entries.askme-host.allow_gateway_injection: true "
            "后重载/重启 Gateway（未创建绑定）。"
        )
    token = _agent_token(ctx)
    if not token:
        return "AskMe 连接失败：找不到 AskMe runtime agent token，未创建绑定。"
    payload = {
        "code": raw_code,
        "profile_name": profile_name,
        "profile_home_hash": _profile_home_hash(ctx),
        "session_key": session_key,
        "session_id": session_id or None,
        "surface": surface,
        "host_kind": host_kind,
    }
    request = request_fn or _request_json
    try:
        resp = request(
            "POST", f"{_base_url(ctx)}/internal/host/bindings",
            payload=payload, token=token,
        )
    except PluginHTTPError as exc:
        code_label = exc.code or "REQUEST_FAILED"
        logger.info("askme connect failed code=%s status=%s", code_label, exc.status)
        if code_label == "BINDING_CONFLICT":
            return "AskMe 连接失败：BINDING_CONFLICT（当前任务或当前会话已有绑定，请在 Panel 明确替换或先断开）"
        return f"AskMe 连接失败：{code_label}（未创建绑定）"
    binding = resp.get("binding") if isinstance(resp, dict) else None
    if not isinstance(binding, dict) or not binding.get("binding_id"):
        return "AskMe 连接失败：返回缺少 binding，未创建绑定。"
    record = {
        "binding_id": binding["binding_id"],
        "task_id": binding.get("task_id"),
        "workspace_id": binding.get("workspace_id"),
        "binding_epoch": int(binding.get("binding_epoch") or 1),
        "session_key": session_key,
        "session_id": session_id,
        "profile_name": profile_name,
        "profile_home_hash": payload["profile_home_hash"],
        "surface": surface,
        "host_kind": host_kind,
    }
    _remember_binding(ctx, record)
    logger.info("askme connected task=%s binding=%s", binding.get("task_id"), binding.get("binding_id"))
    return "AskMe 已连接。后续工作项会直接送到当前 Hermes 会话，无需手工复制交接文本。请在 AskMe Panel 继续操作。"


def _profile_home_path(ctx: Any) -> Path | None:
    for attr in ("profile_home", "hermes_home", "home"):
        try:
            val = getattr(ctx, attr, None)
            if val:
                p = Path(str(val))
                if (p / "plugins").is_dir():
                    return p
        except Exception:
            pass
    try:
        p = Path(__file__).resolve().parents[2]
        if (p / "plugins").is_dir():
            return p
    except Exception:
        pass
    return None


@contextlib.contextmanager
def _profile_scope_for_llm(ctx: Any):
    """Bind the plugin's profile secret scope for host-owned LLM calls on background threads."""
    home = _profile_home_path(ctx)
    if home is None:
        yield
        return
    with contextlib.ExitStack() as stack:
        try:
            from agent.runtime_scope import bind_profile_scope
            stack.enter_context(bind_profile_scope(home))
        except Exception as exc:
            logger.info("askme llm profile scope bind failed: %s", type(exc).__name__)
        yield


def _handle_method_recommendations(ctx: Any, request: Any, base: str, token: str, binding_id: str) -> None:
    """Button-triggered, one-shot LLM recommendation of questioning method."""
    try:
        llm = getattr(ctx, "llm", None)
        complete = getattr(llm, "complete_structured", None) if llm is not None else None
        if not callable(complete):
            return
        listing = request(
            "GET",
            f"{base}/internal/host/method-recommendations?binding_id={urllib.parse.quote(binding_id, safe='')}",
            payload=None, token=token,
        )
        items = listing.get("items", []) if isinstance(listing, dict) else []
        for item in items:
            task_id = item.get("task_id")
            if not task_id:
                continue
            methods = item.get("methods") or []
            lines = [f"- {m.get('id')}: {m.get('label')} — {m.get('hint') or m.get('instruction') or ''}" for m in methods]
            prompt = (
                "请为下面这个访谈核心问题选择最合适的默认追问方法。\n"
                f"核心问题：{item.get('question') or ''}\n\n可选方法：\n" + "\n".join(lines) + "\n\n"
                "只返回 JSON：{\"method\": \"方法id\", \"reason\": \"不超过80字符的简短理由（使用用户核心问题的语言）\"}。"
            )
            try:
                with _profile_scope_for_llm(ctx):
                    result = complete(
                        instructions="你是访谈方法顾问。根据核心问题选择最合适的一种追问方法，并给出简短理由；理由使用用户核心问题的语言。",
                        input=[{"type": "text", "text": prompt}],
                        json_schema={
                            "type": "object", "additionalProperties": False,
                            "required": ["method", "reason"],
                            "properties": {"method": {"type": "string"}, "reason": {"type": "string"}},
                        },
                        json_mode=True, purpose="askme.method_recommendation", max_tokens=300, timeout=45,
                    )
                parsed = getattr(result, "parsed", None)
                if isinstance(parsed, str):
                    parsed = json.loads(parsed)
                if not isinstance(parsed, dict):
                    parsed = json.loads(getattr(result, "text", "{}") or "{}")
                method = str(parsed.get("method") or "")
                if method not in {str(m.get("id")) for m in methods}:
                    raise ValueError("recommended method id is not in catalog")
                request(
                    "POST", f"{base}/internal/host/method-recommendations/{urllib.parse.quote(str(task_id), safe='')}/complete",
                    payload={"method": method, "reason": str(parsed.get("reason") or "")[:300]}, token=token,
                )
            except Exception as exc:
                logger.info("askme method recommendation failed: %s", type(exc).__name__)
                try:
                    request(
                        "POST", f"{base}/internal/host/method-recommendations/{urllib.parse.quote(str(task_id), safe='')}/complete",
                        payload={"error": f"{type(exc).__name__}: {exc}"[:300]}, token=token,
                    )
                except Exception:
                    pass
    except Exception as exc:
        logger.info("askme method recommendation poll failed: %s", type(exc).__name__)


def _handle_strategy_recommendations(ctx: Any, request: Any, base: str, token: str, binding_id: str) -> None:
    """Button-triggered, one-shot LLM recommendation of the learning strategy."""
    try:
        llm = getattr(ctx, "llm", None)
        complete = getattr(llm, "complete_structured", None) if llm is not None else None
        if not callable(complete):
            return
        listing = request(
            "GET",
            f"{base}/internal/host/strategy-recommendations?binding_id={urllib.parse.quote(binding_id, safe='')}",
            payload=None, token=token,
        )
        items = listing.get("items", []) if isinstance(listing, dict) else []
        for item in items:
            task_id = item.get("task_id")
            if not task_id:
                continue
            strategies = item.get("strategies") or []
            lines = []
            for st in strategies:
                best = "、".join(st.get("best_for") or [])
                lines.append(
                    f"- {st.get('id')}: {st.get('name')} — {st.get('tagline') or ''}"
                    + (f"；适合：{best}" if best else "")
                )
            task_mode = item.get("task_mode") or "handoff"
            material = str(item.get("material_excerpt") or "").strip()
            prompt = (
                "请为下面这个 AskMe 任务选择最合适的一种学习模式。\n"
                f"任务模式：{task_mode}（handoff=谋定/执行准备，coach=教练/理解学习）\n"
                f"核心问题：{item.get('question') or ''}\n"
                f"任务说明：{item.get('description') or '（无）'}\n"
                + (f"学习材料摘录：\n{material}\n\n" if material else "学习材料：无\n")
                + "可选学习模式（id: 名称 — 定位；适合）：\n" + "\n".join(lines) + "\n\n"
                "选择原则：先判断任务目标和材料类型；不要默认选 adaptive，只在任务没有明确学习目标、"
                "信息不足或更适合通用自适应时选 adaptive。例如：读论文/公式推导/层级依赖强→prereq_backward "
                "或 paper_3pass；考试复习/基础达标→mastery 或 exam_drill；背公式术语→retrieval_spaced；"
                "检验是否真懂/复述→feynman_teachback；概念辨析/批判→socratic 或 contrastive；"
                "应用题/案例→case_pbl；做作品/编程实践→project_based；科研假设→inquiry；"
                "建知识网络→concept_map；反思推理→metacognition；解题支架→scaffolding；混题型→interleaving。"
                "只返回 JSON：{\"strategy_id\": \"模式id\", \"reason\": \"不超过100字符的简短理由（使用用户核心问题的语言）\"}。"
            )
            try:
                with _profile_scope_for_llm(ctx):
                    result = complete(
                        instructions="你是 AskMe 的学习策略顾问。根据任务目标、任务模式、材料类型与学习目标，"
                                     "从候选模式中选择最合适的一种，并返回简短理由；理由使用用户核心问题的语言。",
                        input=[{"type": "text", "text": prompt}],
                        json_schema={
                            "type": "object", "additionalProperties": False,
                            "required": ["strategy_id", "reason"],
                            "properties": {"strategy_id": {"type": "string"}, "reason": {"type": "string"}},
                        },
                        json_mode=True, purpose="askme.strategy_recommendation", max_tokens=320, timeout=45,
                    )
                parsed = getattr(result, "parsed", None)
                if isinstance(parsed, str):
                    parsed = json.loads(parsed)
                if not isinstance(parsed, dict):
                    parsed = json.loads(getattr(result, "text", "{}") or "{}")
                strategy_id = str(parsed.get("strategy_id") or "").strip()
                if strategy_id not in {str(s.get("id")) for s in strategies}:
                    raise ValueError("recommended strategy id is not in catalog")
                request(
                    "POST", f"{base}/internal/host/strategy-recommendations/{urllib.parse.quote(str(task_id), safe='')}/complete",
                    payload={"strategy_id": strategy_id, "reason": str(parsed.get("reason") or "")[:300]}, token=token,
                )
            except Exception as exc:
                logger.info("askme strategy recommendation failed: %s", type(exc).__name__)
                try:
                    request(
                        "POST", f"{base}/internal/host/strategy-recommendations/{urllib.parse.quote(str(task_id), safe='')}/complete",
                        payload={"error": f"{type(exc).__name__}: {exc}"[:300]}, token=token,
                    )
                except Exception:
                    pass
    except Exception as exc:
        logger.info("askme strategy recommendation poll failed: %s", type(exc).__name__)


def _post_trace_raw(base: str, token: str, task_id: str, work_item_id: str, kind: str, content: str) -> None:
    try:
        _request_json("POST", f"{base}/internal/host/trace", payload={
            "task_id": task_id, "work_item_id": work_item_id, "kind": kind, "content": str(content)[:4000],
        }, token=token)
    except Exception:
        pass


_TRACE_SESSIONS: dict[str, dict[str, str]] = {}
_INFLIGHT_SESSIONS: dict[str, float] = {}
_CLI_WORKER_SESSIONS: set[str] = set()

_TRACE_TOOL_MESSAGES = {
    "mcp__askme__askme_get_turn_context": "正在阅读问题与上下文…",
    "mcp__askme__askme_commit_analysis": "正在整理这条回答的分析，准备输出信息节点与后续追问…",
    "mcp__askme__askme_commit_initial_candidates": "正在生成首批问题…",
    "mcp__askme__askme_commit_result": "正在整理最终结果…",
}


def _trace_post(ctx: Any, kind: str, content: str, session_id: str = "") -> None:
    try:
        tc = _TRACE_SESSIONS.get(str(session_id or "")) or {}
        task_id = str(tc.get("task_id") or "")
        if not task_id:
            return
        token = _agent_token(ctx)
        if not token:
            return
        _post_trace_raw(_base_url(ctx), token, task_id, str(tc.get("work_item_id") or ""), kind, content)
    except Exception:
        pass


def _parse_envelope_ctx(text: str) -> dict[str, str]:
    import re as _re
    out: dict[str, str] = {}
    for key in ("task_id", "work_item_id", "kind"):
        m = _re.search(rf"^{key}:\s*([^\s]+)", text or "", _re.M)
        if m:
            out[key] = m.group(1).strip()
    return out


_CLI_WORKERS: list[Any] = []


def _hermes_executable() -> Path | None:
    candidates = []
    try:
        local = os.environ.get("LOCALAPPDATA")
        if local:
            candidates.append(Path(local) / "hermes" / "hermes-agent" / "venv" / "Scripts" / "hermes.exe")
    except Exception:
        pass
    import shutil as _shutil
    found = _shutil.which("hermes")
    if found:
        candidates.append(Path(found))
    for c in candidates:
        if c.exists():
            return c
    return None


def _spawn_cli_worker(ctx: Any, binding: dict[str, Any], item: dict[str, Any],
                      base: str, token: str, request: Any, *,
                      owner_session_id: str = "") -> bool:
    """Last-resort delivery: launch a fresh Hermes CLI process for one Work Item.

    Independent of the live gateway injector, so a dead/mismatched gateway
    injection slot can never leave the panel stuck on '等待协作 Agent 接单'.
    """
    exe = _hermes_executable()
    if exe is None:
        return False
    wi_id = item.get("work_item_id")
    if not wi_id:
        return False
    binding_id = binding.get("binding_id")
    epoch = int(binding.get("binding_epoch") or 1)
    try:
        claimed = request(
            "POST", f"{base}/internal/host/work-items/{wi_id}/claim",
            payload={"binding_id": binding_id, "binding_epoch": epoch}, token=token,
        )
    except Exception:
        return False
    claim_token = claimed.get("claim_token") if isinstance(claimed, dict) else None
    if not claim_token:
        return False
    work_item = claimed.get("work_item") if isinstance(claimed, dict) else item.get("work_item") or {}
    envelope = build_envelope(
        event_id=str(item.get("event_id") or ""),
        workspace_id=str(work_item.get("workspace_id") or binding.get("workspace_id") or ""),
        work_item=work_item if isinstance(work_item, dict) else {},
    )
    prompt = (
        envelope + "\nworker_marker: ASKME_CLI_WORKER\n\n"
        "处理这个 AskMe Work Item，严格遵守：\n"
        "1. 先调用一次 skill_view(name='askme') 读取 AskMe 提交规则；不要重复读其他无关 skill。\n"
        "2. AskMe 的 MCP 工具在当前 Hermes CLI 会话里是 deferred tools，**不能直接调用 mcp__askme__xxx**。\n"
        "   必须先 tool_search(query=\"askme_get_turn_context\")，再用 tool_call(name=\"mcp__askme__askme_get_turn_context\", arguments={\"task_id\": \"<信封 task_id>\", \"work_item_id\": \"<信封 work_item_id>\"}) 读取上下文。\n"
        "3. 需要提交结果时，先 tool_search(query=\"askme commit\") 找到对应提交工具（ANALYSIS 用 askme_commit_analysis；OPENING 用 askme_commit_initial_candidates；RESULT 用 askme_commit_result），再用 tool_call 调用提交；提交参数以 get_turn_context 返回的 Context Packet 和 AskMe skill 规则为准。\n"
        "3b. 并行分析时其他 Worker 可能推高 task revision：若提交返回 STALE_REVISION / STALE_BRANCH_REVISION / STALE_QUESTION_REVISION，必须重新调用 askme_get_turn_context 读取最新 revision 与上下文，再按 skill 规则重试提交（不要直接放弃）。\n"
        "4. 只使用 AskMe 相关工具和必要只读工具；不要调用终端、写文件、搜索网页或 manage_connections。\n"
        "5. 提交成功后直接结束，用一两句话总结你提交了什么。"
    )
    tray = _askme_home(ctx) / "runtime" / "cli-workers"
    tray.mkdir(parents=True, exist_ok=True)
    log_path = tray / f"{str(wi_id)}.log"
    env = os.environ.copy()
    env["ASKME_CLI_WORKER"] = "1"
    profile = str(binding.get("profile_name") or _profile_name(ctx) or "default")
    try:
        log = open(log_path, "a", encoding="utf-8")
        proc = subprocess.Popen(
            [str(exe), "-p", profile, "-z", prompt],
            stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            env=env, cwd=str(_profile_home_path(ctx) or Path.home()),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        _CLI_WORKERS.append({
            "proc": proc, "log": log, "wi_id": str(wi_id),
            "owner_session_id": owner_session_id,
        })
        _CLI_WORKERS[:] = [w for w in _CLI_WORKERS if w["proc"].poll() is None]

        def _watch_worker(p=proc, wi=str(wi_id), bid=str(binding_id), ep=epoch, ct=claim_token):
            # If the worker exits without committing (crash / failed turn), release the
            # claim so another delivery attempt can pick it up instead of waiting 900s.
            try:
                wait = getattr(p, "wait", None)
                if callable(wait):
                    try:
                        wait(timeout=600)
                    except TypeError:
                        wait()
                    except Exception:
                        try:
                            p.terminate()
                        except Exception:
                            pass
                _request_json(
                    "POST", f"{base}/internal/host/work-items/{wi}/release",
                    payload={"claim_token": ct, "binding_id": bid, "binding_epoch": ep},
                    token=token, timeout=5.0,
                )
            except Exception:
                pass

        try:
            threading.Thread(target=_watch_worker, name=f"askme-cli-watch-{str(wi_id)[:12]}", daemon=True).start()
        except Exception:
            pass
    except Exception as exc:
        logger.warning("askme cli worker spawn failed: %s", type(exc).__name__)
        try:
            request("POST", f"{base}/internal/host/work-items/{wi_id}/release",
                    payload={"claim_token": claim_token, "binding_id": binding_id, "binding_epoch": epoch}, token=token)
        except Exception:
            pass
        return False
    try:
        request("POST", f"{base}/internal/host/work-items/{wi_id}/delivered",
                payload={"claim_token": claim_token, "binding_id": binding_id, "binding_epoch": epoch}, token=token)
        request("POST", f"{base}/internal/host/work-items/{wi_id}/started",
                payload={"binding_id": binding_id, "binding_epoch": epoch}, token=token, timeout=2.0)
    except Exception:
        pass
    logger.warning("askme cli worker launched work_item=%s", wi_id)
    task_id = str(work_item.get("task_id") or binding.get("task_id") or "")
    if task_id:
        _post_trace_raw(base, token, task_id, str(wi_id), "progress", "正在唤醒协作 Agent 分析这条回答…")
    return True


def poll_once(ctx: Any, *, request_fn: Any = None, now: Any = None) -> dict[str, int]:
    request = request_fn or _request_json
    counts = {"bindings": 0, "delivered": 0, "failed": 0, "skipped": 0, "stale": 0, "deferred": 0}
    token = _agent_token(ctx)
    if not token:
        return counts
    base = _base_url(ctx)
    _heartbeat_panel_modes(ctx, request_fn=request, base=base, token=token)
    if request is _request_json:
        _sync_profile_bindings(ctx, request, base, token)
    current_kind = _host_kind(ctx)
    injector_ready = _injector_ready(ctx)
    locked = _locked_sessions(ctx)
    delivered_sessions: set[str] = set()
    for binding in list(_bindings(ctx)):
        if binding.get("host_kind") != current_kind:
            counts["skipped"] += 1
            continue
        # Never deliver a Work Item into a session that is not in AskMe mode:
        # otherwise the panel could queue answers no agent will process.
        if not binding.get("session_id") or binding.get("session_id") not in locked:
            counts["skipped"] += 1
            continue
        counts["bindings"] += 1
        binding_id = binding.get("binding_id")
        epoch = int(binding.get("binding_epoch") or 1)
        session_key = binding.get("session_key")
        if not binding_id or not session_key:
            counts["skipped"] += 1
            continue
        bound_sid = str(binding.get("session_id") or "")
        mark = _turn_marks(ctx).get(bound_sid)
        now_ts = time.time()
        if (bound_sid in delivered_sessions
                or now_ts - float(_INFLIGHT_SESSIONS.get(bound_sid, 0) or 0) < 30
                or (isinstance(mark, dict) and now_ts - float(mark.get("ts") or 0) < 600)):
            counts["deferred"] += 1
            continue
        try:
            request(
                "POST", f"{base}/internal/host/bindings/{binding_id}/heartbeat",
                payload={
                    "profile_name": binding.get("profile_name"),
                    "profile_home_hash": binding.get("profile_home_hash") or _profile_home_hash(ctx),
                    "session_key": binding.get("session_key"),
                    "surface": binding.get("surface"),
                },
                token=token,
            )
        except PluginHTTPError as exc:
            if exc.code == "BINDING_NOT_ACTIVE":
                _forget_binding(ctx, binding_id)
            if exc.code in ("BINDING_NOT_ACTIVE", "BINDING_CONFLICT"):
                counts["skipped"] += 1
                continue
        if binding_id:
            _handle_method_recommendations(ctx, request, base, token, binding_id)
            _handle_strategy_recommendations(ctx, request, base, token, binding_id)
            _report_agent_status(ctx, request, base, token, binding)
        if not injector_ready:
            now_ts = time.time()
            try:
                since = float(_state_get(ctx, "injector_false_since", 0) or 0)
            except Exception:
                since = 0.0
            if not since:
                _state_set(ctx, "injector_false_since", now_ts)
                since = now_ts
            if now_ts - since < 3.0:
                counts["deferred"] += 1
                continue
            logger.warning("askme injector flag false >3s; attempting delivery without gate")
        else:
            _state_set(ctx, "injector_false_since", 0)
        try:
            listing = request(
                "GET", f"{base}/internal/host/outbox?binding_id={binding_id}",
                payload=None, token=token,
            )
        except PluginHTTPError:
            counts["skipped"] += 1
            continue
        items = listing.get("items", []) if isinstance(listing, dict) else []
        # Deliver directly into the bound Hermes conversation so the user sees each
        # AskMe work item and the Agent's processing in the Agent panel.
        # Legacy/test path (no subagent_lifecycle): inject one Work Item into the session.
        for item in items[:1]:
            if not isinstance(item, dict):
                continue
            work_item = item.get("work_item") or {}
            work_item_id = item.get("work_item_id")
            if not work_item_id:
                continue
            workspace_id = work_item.get("workspace_id") or binding.get("workspace_id") or ""
            event_id = str(item.get("event_id") or "")
            try:
                claimed = request(
                    "POST", f"{base}/internal/host/work-items/{work_item_id}/claim",
                    payload={"binding_id": binding_id, "binding_epoch": epoch},
                    token=token,
                )
            except PluginHTTPError:
                counts["skipped"] += 1
                continue
            claim_token = claimed.get("claim_token") if isinstance(claimed, dict) else None
            claimed_work_item = claimed.get("work_item") if isinstance(claimed, dict) else None
            if not claim_token:
                counts["failed"] += 1
                continue
            envelope = build_envelope(
                event_id=event_id, workspace_id=workspace_id,
                work_item=claimed_work_item if isinstance(claimed_work_item, dict) else work_item,
            )
            injected = False
            error_code = "INJECT_FAILED"
            try:
                inject = getattr(ctx, "inject_message", None)
                if callable(inject):
                    injected = bool(inject(envelope, role="user", session_key=session_key))
                    if not injected:
                        logger.warning("askme envelope inject returned False binding=%s", binding_id)
                else:
                    error_code = "INJECT_UNAVAILABLE"
            except Exception:
                injected = False
                error_code = "INJECT_EXCEPTION"
            if injected:
                _INFLIGHT_SESSIONS[bound_sid] = time.time()
                delivered_sessions.add(bound_sid)
                try:
                    request(
                        "POST", f"{base}/internal/host/work-items/{work_item_id}/delivered",
                        payload={
                            "claim_token": claim_token, "binding_id": binding_id,
                            "binding_epoch": epoch,
                        },
                        token=token,
                    )
                    counts["delivered"] += 1
                    fails = _state_get(ctx, "inject_false_counts", {})
                    if isinstance(fails, dict) and binding_id in fails:
                        fails.pop(binding_id, None)
                        _state_set(ctx, "inject_false_counts", fails)
                except PluginHTTPError:
                    counts["failed"] += 1
                continue
            if error_code == "INJECT_FAILED":
                # A single False is not proof of a dead session (e.g. startup
                # race/transient route miss): release the claim and retry with
                # backoff. Only repeated consecutive False marks STALE; that
                # path does not consume delivery-failure budget.
                try:
                    request(
                        "POST", f"{base}/internal/host/work-items/{work_item_id}/release",
                        payload={
                            "claim_token": claim_token, "binding_id": binding_id,
                            "binding_epoch": epoch,
                        },
                        token=token,
                    )
                except PluginHTTPError:
                    pass
                fails = _state_get(ctx, "inject_false_counts", {})
                if not isinstance(fails, dict):
                    fails = {}
                fails[binding_id] = int(fails.get(binding_id, 0)) + 1
                _state_set(ctx, "inject_false_counts", fails)
                if fails[binding_id] < STALE_AFTER_INJECT_FALSE:
                    counts["deferred"] += 1
                    break
                try:
                    request(
                        "POST", f"{base}/internal/host/bindings/{binding_id}/stale",
                        payload={"reason": "TARGET_SESSION_NOT_LIVE"},
                        token=token,
                    )
                except PluginHTTPError:
                    pass
                _forget_binding(ctx, binding_id)
                counts["stale"] += 1
                break
            try:
                request(
                    "POST", f"{base}/internal/host/work-items/{work_item_id}/delivery-failed",
                    payload={
                        "claim_token": claim_token, "binding_id": binding_id,
                        "binding_epoch": epoch, "error_code": error_code,
                        "error_message": "AskMe keyed injection was not accepted",
                    },
                    token=token,
                )
                counts["failed"] += 1
            except PluginHTTPError:
                counts["failed"] += 1
    return counts


def _poller_loop(ctx: Any, stop: threading.Event | None = None) -> None:
    interval = POLL_INTERVAL_SECONDS
    while stop is None or not stop.is_set():
        try:
            poll_once(ctx)
        except Exception as exc:  # never log payload/secrets
            logger.warning("askme poller error: %s", type(exc).__name__)
        time.sleep(interval)


def _start_poller(ctx: Any) -> None:
    if os.environ.get("ASKME_DISABLE_POLLER") == "1" or os.environ.get("ASKME_CLI_WORKER") == "1":
        return
    key = id(ctx)
    if key in _THREADS:
        return
    stop = threading.Event()
    _THREADS[key] = stop

    async def _task():
        while not stop.is_set():
            try:
                await asyncio.to_thread(poll_once, ctx)
            except Exception as exc:
                logger.warning("askme poller error: %s", type(exc).__name__)
            await asyncio.sleep(POLL_INTERVAL_SECONDS)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None and hasattr(ctx, "spawn_task"):
        try:
            ctx.spawn_task(_task(), name="askme-host-poller")
            return
        except Exception:
            pass
    threading.Thread(target=_poller_loop, args=(ctx, stop), name="askme-host-poller", daemon=True).start()


def _on_unload() -> None:
    for stop in list(_THREADS.values()):
        stop.set()
    _THREADS.clear()
    with _ASKME_WORKER_LOCK:
        _ASKME_WORKER_SESSIONS.clear()


# ---------------------------------------------------------------------------
# B9 turn guard (§8.4)
# ---------------------------------------------------------------------------

def _turn_marks(ctx: Any) -> dict[str, dict[str, Any]]:
    value = _state_get(ctx, "turn_marks", {})
    return dict(value) if isinstance(value, dict) else {}


def _save_turn_marks(ctx: Any, marks: dict[str, dict[str, Any]]) -> None:
    _state_set(ctx, "turn_marks", marks)


def _prune_session_marks(ctx: Any, session_id: str, current_turn_id: str) -> None:
    marks = _turn_marks(ctx)
    mark = marks.get(session_id)
    if isinstance(mark, dict):
        old_turn = str(mark.get("turn_id") or "")
        if current_turn_id and old_turn and old_turn != current_turn_id:
            marks.pop(session_id, None)
            _save_turn_marks(ctx, marks)


def _mark_turn(ctx: Any, session_id: str, turn_id: str, *, source: str = "intent", work_kind: str = "") -> None:
    if not session_id:
        return
    with _TURN_GUARD_LOCK:
        marks = _turn_marks(ctx)
        marks[session_id] = {
            "turn_id": str(turn_id or ""), "source": source,
            "work_kind": str(work_kind or "").upper(), "ts": time.time(),
        }
        _save_turn_marks(ctx, marks)


def _is_marked(ctx: Any, session_id: str, turn_id: str) -> bool:
    if not session_id:
        return False
    mark = _turn_marks(ctx).get(session_id)
    if not isinstance(mark, dict):
        return False
    stored_turn = str(mark.get("turn_id") or "")
    if turn_id and stored_turn and stored_turn != turn_id:
        return False
    return True


def _turn_work_kind(ctx: Any, session_id: str, turn_id: str) -> str:
    if not session_id:
        return ""
    mark = _turn_marks(ctx).get(session_id)
    if not isinstance(mark, dict):
        return ""
    stored_turn = str(mark.get("turn_id") or "")
    if turn_id and stored_turn and stored_turn != turn_id:
        return ""
    return str(mark.get("work_kind") or "").upper()


def _envelope_work_kind(text: str) -> str:
    m = re.search(r"^kind:\s*([A-Za-z_]+)\s*$", text or "", re.MULTILINE)
    return m.group(1).upper() if m else ""


def _clear_turn(ctx: Any, session_id: str, turn_id: str = "") -> None:
    if not session_id:
        return
    with _TURN_GUARD_LOCK:
        marks = _turn_marks(ctx)
        mark = marks.get(session_id)
        if not isinstance(mark, dict):
            return
        if not turn_id or not mark.get("turn_id") or str(mark.get("turn_id")) == turn_id:
            marks.pop(session_id, None)
            _save_turn_marks(ctx, marks)


def _message_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, dict):
                if isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item.get("content"), str):
                    parts.append(item["content"])
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    if isinstance(value, dict):
        if isinstance(value.get("text"), str):
            return value["text"]
        if isinstance(value.get("content"), str):
            return value["content"]
    return ""


def _is_askme_envelope(user_message: Any) -> bool:
    text = _message_text(user_message)
    if not text:
        return False
    stripped = text.lstrip()
    if stripped.startswith("[AskMe Work Item]") or "请先读取 AskMe Context" in text:
        return True
    if "askme_get_result_context" in text or "askme_get_panel_launch" in text:
        return True
    return False


_ENVELOPE_FIELD_RE = re.compile(r"^(work_item_id|task_id|kind):\s*(.*?)\s*$", re.MULTILINE)


def _notify_work_item_started(ctx: Any, text: str) -> bool:
    """Best-effort started ack when the Agent's turn actually begins on a Work Item.

    Extends redelivery_after so long analyses are not re-injected, and lets Panel
    show the real "协作 Agent 正在思考…" state. Never raises into the hook.
    """
    try:
        if not (text or "").lstrip().startswith("[AskMe Work Item]"):
            return False
        fields = {m.group(1): m.group(2).strip() for m in _ENVELOPE_FIELD_RE.finditer(text)}
        wi_id = fields.get("work_item_id") or ""
        task_id = fields.get("task_id") or ""
        if not wi_id or not task_id:
            return False
        bindings = [
            b for b in _bindings(ctx)
            if b.get("binding_id") and str(b.get("task_id") or "") == task_id
        ]
        if not bindings:
            return False
        binding = bindings[-1]
        token = _agent_token(ctx)
        if not token:
            return False
        payload: dict[str, Any] = {"binding_id": str(binding["binding_id"])}
        if binding.get("binding_epoch") is not None:
            try:
                payload["binding_epoch"] = int(binding["binding_epoch"])
            except Exception:
                pass
        _request_json(
            "POST",
            f"{_base_url(ctx)}/internal/host/work-items/{urllib.parse.quote(str(wi_id), safe='')}/started",
            payload=payload, token=token, timeout=2.0,
        )
        return True
    except Exception as exc:
        logger.warning("askme started ack failed: %s", type(exc).__name__)
        return False


def _is_slash_open_command(user_message: Any) -> bool:
    text = _message_text(user_message).strip()
    return bool(text and _ASKME_SLASH_OPEN_RE.match(text))


def _is_slash_exit_command(user_message: Any) -> bool:
    text = _message_text(user_message).strip()
    return bool(text and _ASKME_SLASH_EXIT_RE.match(text))


def _panel_sessions_path(ctx: Any) -> Path:
    """Profile/thread-independent lock file shared by command handlers and poller.

    Hermes' ctx.state.data_dir depends on the active HERMES_HOME at call time,
    which differs between the slash-command handler and the background poller
    thread. Keeping panel-session locks in AskMe Home avoids that split.
    """
    return _askme_home(ctx) / "runtime" / "panel_mode_sessions.json"


def _locked_sessions(ctx: Any) -> dict[str, dict[str, Any]]:
    path = _panel_sessions_path(ctx)
    with _PANEL_LOCKS_LOCK:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(k): v for k, v in data.items() if isinstance(v, dict)}


def _write_locked_sessions(ctx: Any, sessions: dict[str, dict[str, Any]]) -> None:
    path = _panel_sessions_path(ctx)
    with _PANEL_LOCKS_LOCK:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(sessions, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except Exception:
            pass


def _lock_session(ctx: Any, session_id: str, mode_id: str = "") -> None:
    if not session_id:
        return
    sessions = _locked_sessions(ctx)
    sessions[session_id] = {"ts": time.time(), "mode_id": mode_id or ""}
    _write_locked_sessions(ctx, sessions)


def _unlock_session(ctx: Any, session_id: str) -> str:
    if not session_id:
        return ""
    sessions = _locked_sessions(ctx)
    removed = sessions.pop(session_id, None)
    if removed is not None:
        _write_locked_sessions(ctx, sessions)
        return str((removed or {}).get("mode_id") or "")
    return ""


def _activate_panel_mode(ctx: Any, *, session_id: str = "", request_fn: Any = None) -> str:
    request = request_fn or _request_json
    token = _agent_token(ctx)
    if not token:
        return ""
    try:
        resp = request(
            "POST", f"{_base_url(ctx)}/internal/panel-mode/activate",
            payload={"label": _profile_name(ctx), "session_id": session_id, "ttl_seconds": PANEL_MODE_TTL_SECONDS},
            token=token, timeout=4.0,
        )
    except Exception as exc:
        logger.info("askme panel-mode activation failed: %s", exc)
        return ""
    mode_id = resp.get("mode_id") if isinstance(resp, dict) else ""
    if not mode_id:
        logger.info("askme panel-mode activation returned no mode_id")
        return ""
    return str(mode_id)


def _deactivate_panel_mode(ctx: Any, mode_id: str = "", *, all_sessions: bool = False, request_fn: Any = None) -> None:
    if not mode_id and not all_sessions:
        return
    request = request_fn or _request_json
    token = _agent_token(ctx)
    if not token:
        return
    payload = {"all_sessions": True} if (all_sessions and not mode_id) else {"mode_id": mode_id}
    try:
        request(
            "POST", f"{_base_url(ctx)}/internal/panel-mode/deactivate",
            payload=payload, token=token, timeout=4.0,
        )
    except Exception:
        pass


def _heartbeat_panel_modes(ctx: Any, *, request_fn: Any, base: str, token: str) -> None:
    sessions = _locked_sessions(ctx)
    mode_ids = [str(v.get("mode_id")) for v in sessions.values() if isinstance(v, dict) and v.get("mode_id")]
    if not mode_ids:
        return
    try:
        resp = request_fn(
            "POST", f"{base}/internal/panel-mode/heartbeat",
            payload={"mode_ids": mode_ids, "ttl_seconds": PANEL_MODE_TTL_SECONDS},
            token=token, timeout=4.0,
        )
    except Exception:
        return
    valid = resp.get("valid_mode_ids") if isinstance(resp, dict) else None
    if isinstance(valid, list):
        valid_set = {str(x) for x in valid}
        kept = {
            sid: rec for sid, rec in sessions.items()
            if not rec.get("mode_id") or str(rec.get("mode_id")) in valid_set
        }
        if kept != sessions:
            _write_locked_sessions(ctx, kept)


def _is_session_locked(ctx: Any, session_id: str) -> bool:
    if not session_id:
        return False
    return session_id in _locked_sessions(ctx)


def _is_delegated_child(ctx: Any) -> bool:
    try:
        fn = getattr(ctx, "in_delegated_child", None)
        return bool(fn()) if callable(fn) else False
    except Exception:
        return False


def _binding_for_session(ctx: Any, session_id: str) -> dict[str, Any] | None:
    for b in _bindings(ctx):
        if b.get("session_id") == session_id and b.get("binding_id") and b.get("session_key"):
            return b
    return None


def _parallel_worker_mode(ctx: Any) -> bool:
    # Kept for compatibility: parallel execution is available whenever the Hermes CLI
    # executable exists; it no longer depends on ctx.subagent_lifecycle.
    return _hermes_executable() is not None


def _active_cli_worker_count() -> int:
    alive = []
    for w in _CLI_WORKERS:
        proc = w.get("proc")
        if proc is not None and proc.poll() is None:
            alive.append(w)
        else:
            try:
                w.get("log") and w["log"].close()
            except Exception:
                pass
    _CLI_WORKERS[:] = alive
    return len(alive)


def _fetch_backend_bindings(ctx: Any, base: str, token: str) -> list[dict[str, Any]]:
    """Fetch this Hermes profile's ACTIVE bindings straight from the daemon.

    Used as a fallback by the parallel dispatcher so it never depends on the
    plugin state file having been synced first by the poller thread.
    """
    try:
        resp = _request_json(
            "GET",
            f"{base}/internal/host/bindings?profile_name={urllib.parse.quote(_profile_name(ctx))}"
            f"&profile_home_hash={_profile_home_hash(ctx)}&host_kind={_host_kind(ctx)}",
            payload=None, token=token, timeout=5.0,
        )
    except Exception:
        return []
    items = resp.get("bindings") if isinstance(resp, dict) else None
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for b in items:
        if not isinstance(b, dict):
            continue
        if not b.get("binding_id") or not b.get("session_key"):
            continue
        out.append({
            "binding_id": b["binding_id"],
            "task_id": b.get("task_id"),
            "workspace_id": b.get("workspace_id"),
            "binding_epoch": int(b.get("binding_epoch") or 1),
            "session_key": b["session_key"],
            "session_id": b.get("session_id") or "",
            "profile_name": b.get("profile_name") or _profile_name(ctx),
            "profile_home_hash": b.get("profile_home_hash") or _profile_home_hash(ctx),
            "surface": b.get("surface") or "local",
            "host_kind": b.get("host_kind") or _host_kind(ctx),
        })
    return out


def _spawn_parallel_dispatcher(ctx: Any, session_id: str) -> None:
    """Start one background dispatcher thread per locked panel session.

    The thread ONLY does HTTP bookkeeping and spawns independent `hermes -z`
    CLI worker subprocesses for extra Work Items. It deliberately does not call
    ctx.subagent_lifecycle from this thread: the public Hermes API supports
    launching subagents only from an active agent hook/tool, not from an
    arbitrary plugin-started thread. The main conversation keeps handling the
    first envelope visibly; extra pending items run concurrently as CLI workers.
    """
    if not session_id or _is_delegated_child(ctx):
        return
    with _PANEL_LOCKS_LOCK:
        existing = _PARALLEL_DISPATCHERS.get(session_id)
        if existing is not None and getattr(existing, "is_alive", lambda: False)():
            return
        try:
            parent_ctx = contextvars.copy_context()
        except Exception:
            parent_ctx = None
        def _runner() -> None:
            try:
                if parent_ctx is not None:
                    parent_ctx.run(_parallel_dispatch_thread, ctx, session_id)
                else:
                    _parallel_dispatch_thread(ctx, session_id)
            finally:
                _PARALLEL_DISPATCHERS.pop(session_id, None)
        thread = threading.Thread(target=_runner, name=f"askme-parallel-{session_id[:12]}", daemon=True)
        _PARALLEL_DISPATCHERS[session_id] = thread
        try:
            thread.start()
        except Exception as exc:
            _PARALLEL_DISPATCHERS.pop(session_id, None)
            logger.info("askme parallel dispatcher start failed: %s", type(exc).__name__)


def _parallel_dispatch_thread(ctx: Any, session_id: str) -> None:
    try:
        while _is_session_locked(ctx, session_id):
            try:
                _dispatch_parallel_batch(ctx, session_id)
            except Exception as exc:
                logger.info("askme parallel dispatch error: %s: %s", type(exc).__name__, str(exc)[:200])
            time.sleep(1.0)
    finally:
        # Workers are independent subprocesses; leave already-started workers to finish
        # and commit their Work Item. New work stops as soon as the panel session unlocks.
        pass


def _dispatch_parallel_batch(ctx: Any, session_id: str, *_legacy_args: Any) -> int:
    """Spawn CLI workers for pending items beyond the main-session slot.

    Concurrency budget: ASKME_MAX_WORKERS (default 3) includes one slot for the
    main conversation, so at most (MAX_WORKERS - 1 - active_cli_workers) extra
    CLI workers are started across the bindings of this session.
    """
    token = _agent_token(ctx)
    if not token or _hermes_executable() is None:
        return 0
    capacity = max(0, MAX_WORKERS - 1 - _active_cli_worker_count())
    if capacity <= 0:
        return 0
    base = _base_url(ctx)
    try:
        bindings = [b for b in _bindings(ctx)
                    if b.get("session_id") == session_id and b.get("binding_id") and b.get("session_key")]
    except Exception:
        bindings = []
    if not bindings:
        one = _binding_for_session(ctx, session_id)
        bindings = [one] if one else []
    if not bindings:
        bindings = [
            b for b in _fetch_backend_bindings(ctx, base, token)
            if b.get("session_id") == session_id
        ]
    launched = 0
    for binding in bindings:
        if capacity <= 0:
            break
        binding_id = binding["binding_id"]
        try:
            listing = _request_json(
                "GET", f"{base}/internal/host/outbox?binding_id={binding_id}", payload=None, token=token,
            )
        except Exception:
            continue
        items = listing.get("items", []) if isinstance(listing, dict) else []
        for item in items:
            if capacity <= 0:
                break
            if not isinstance(item, dict):
                continue
            work_item = item.get("work_item") or {}
            if not str(work_item.get("kind") or "").strip():
                continue
            if not item.get("work_item_id"):
                continue
            if _spawn_cli_worker(ctx, binding, item, base, token, _request_json,
                                 owner_session_id=session_id):
                launched += 1
                capacity -= 1
    return launched

def _agent_context_path(ctx: Any) -> Path:
    return _askme_home(ctx) / "runtime" / "agent_context.json"


def _profile_model_info(ctx: Any) -> dict[str, str]:
    home = _profile_home_path(ctx)
    info = {"model": "", "provider": "", "thinking": ""}
    if home is None:
        return info
    try:
        import re as _re
        text = (home / "config.yaml").read_text(encoding="utf-8")
        m = _re.search(r"^\s*reasoning_effort:\s*[\"']?([^\"'\n#]+)", text, _re.M)
        if m:
            info["thinking"] = m.group(1).strip()
        dm = _re.search(r"^model:\s*\n(?:[ \t]+.*\n)*?[ \t]+default:\s*[\"']?([^\"'\n#]+)", text, _re.M)
        if dm:
            info["model"] = dm.group(1).strip()
        pm = _re.search(r"^model:\s*\n(?:[ \t]+.*\n)*?[ \t]+provider:\s*[\"']?([^\"'\n#]+)", text, _re.M)
        if pm:
            info["provider"] = pm.group(1).strip()
    except Exception:
        pass
    return info


def _remember_agent_context(ctx: Any, session_id: str, model: str, platform: str) -> None:
    if not session_id or not _is_session_locked(ctx, session_id):
        return
    try:
        path = _agent_context_path(ctx)
        path.parent.mkdir(parents=True, exist_ok=True)
        cfg = _profile_model_info(ctx)
        payload = {
            "session_id": str(session_id),
            "model": str(model or cfg.get("model") or ""),
            "provider": str(cfg.get("provider") or ""),
            "platform": str(platform or ""),
            "thinking": cfg.get("thinking") or "default",
            "updated_at": time.time(),
        }
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def _report_agent_status(ctx: Any, request: Any, base: str, token: str, binding: dict[str, Any]) -> None:
    try:
        cfg = _profile_model_info(ctx)
        data = {}
        path = _agent_context_path(ctx)
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8")) or {}
            except Exception:
                data = {}
        if str(data.get("session_id") or "") != str(binding.get("session_id") or ""):
            data = {}
        now = time.time()
        last = float(_state_get(ctx, "agent_status_sent_ts", 0) or 0)
        if now - last < 6.0:
            return
        _state_set(ctx, "agent_status_sent_ts", now)
        request(
            "POST", f"{base}/internal/host/agent-status",
            payload={
                "binding_id": binding.get("binding_id"),
                "session_id": binding.get("session_id") or "",
                "model": data.get("model") or cfg.get("model") or "",
                "thinking": data.get("thinking") or cfg.get("thinking") or "default",
                "platform": data.get("platform") or binding.get("surface") or "",
            }, token=token,
        )
    except Exception as exc:
        logger.info("askme agent status report failed: %s", type(exc).__name__)


def _guard_pre_llm_call(ctx: Any, *, session_id: str = "", turn_id: str = "",
                        user_message: Any = None, model: str = "", platform: str = "",
                        conversation_history: Any = None, **_: Any) -> Any:
    try:
        sid = str(session_id or "")
        tid = str(turn_id or "")
        _remember_agent_context(ctx, sid, model, platform)
        _prune_session_marks(ctx, sid, tid)
        text = _message_text(user_message)
        if _ASKME_WORKER_MARKER in text or _ASKME_WORKER_CONTEXT.get():
            if sid:
                with _ASKME_WORKER_LOCK:
                    if len(_ASKME_WORKER_SESSIONS) > 200:
                        _ASKME_WORKER_SESSIONS.clear()
                    _ASKME_WORKER_SESSIONS.add(sid)
        cli_worker = os.environ.get("ASKME_CLI_WORKER") == "1" or "worker_marker: ASKME_CLI_WORKER" in text
        if cli_worker:
            _CLI_WORKER_SESSIONS.add(sid)
        if _is_askme_envelope(text) and (cli_worker or _is_session_locked(ctx, sid)):
            fields = _parse_envelope_ctx(text)
            if fields.get("task_id") and sid not in _TRACE_SESSIONS:
                _TRACE_SESSIONS[sid] = {"task_id": fields.get("task_id") or "", "work_item_id": fields.get("work_item_id") or ""}
                _trace_post(ctx, "progress", "协作 Agent 已接单，正在阅读问题与上下文…", sid)
        # 1) Work-Item envelopes arm the AskMe-bound tool boundary, but only while
        # this session is actually in AskMe panel mode.
        if sid and text.lstrip().startswith("[AskMe Wake]"):
            if not _is_session_locked(ctx, sid):
                return None
            _spawn_parallel_dispatcher(ctx, sid)
            return {
                "action": "block",
                "message": "AskMe 调度器已启动：工作项由独立无历史子代理处理，主会话不读取任务内容。",
            }
        if sid and _is_askme_envelope(text):
            delegated = _is_delegated_child(ctx) or cli_worker
            if not _is_session_locked(ctx, sid) and not delegated:
                return {
                    "action": "block",
                    "message": "AskMe 面板模式已结束，已忽略这个工作项；请在终端输入 /askme 重新进入面板模式。",
                }
            _mark_turn(ctx, sid, tid, source="envelope", work_kind=_envelope_work_kind(text))
            if not delegated:
                _notify_work_item_started(ctx, text)
                # Main session handles the first envelope visibly; fan the rest of the
                # pending Work Items out to parallel subagents (brainstorm concurrency).
                _spawn_parallel_dispatcher(ctx, sid)
            return None
        # 2) Only the exact /askme slash command opens the workbench; natural
        # language phrases are never launch commands.
        if _is_slash_open_command(text):
            if not sid:
                return {"action": "block", "message": "AskMe 工作台未启动：未拿到当前会话标识，无法锁定面板模式。"}
            ok, info = open_askme_panel(ctx, session_id=sid, turn_id=tid)
            if ok:
                mode_id = _activate_panel_mode(ctx, session_id=sid)
                if not mode_id:
                    return {"action": "block", "message": f"AskMe 工作台已打开，但无法激活面板模式（请确认本地 AskMe 服务可用）：{info}"}
                _lock_session(ctx, sid, mode_id)
                return {
                    "action": "block",
                    "message": (
                        f"已用系统默认浏览器打开 AskMe 工作台：{info}\n"
                        "已进入 AskMe 面板模式：请在浏览器工作台操作，终端普通对话已停用。"
                        "输入 /askme-exit 可退出。"
                    ),
                }
            return {"action": "block", "message": f"AskMe 工作台打开失败：{info}"}
        if _is_slash_exit_command(text):
            if sid:
                mode_id = _unlock_session(ctx, sid)
                _deactivate_panel_mode(ctx, mode_id)
            else:
                sessions = _locked_sessions(ctx)
                for key in list(sessions):
                    _unlock_session(ctx, key)
                _deactivate_panel_mode(ctx, "", all_sessions=True)
            return {"action": "block", "message": "已退出 AskMe 面板模式，终端对话恢复。"}
        # 3) Panel-only channel: while this session is in AskMe mode, ordinary chat
        # messages never reach the host LLM; only plugin-injected Work Items pass.
        if _is_session_locked(ctx, sid):
            return {
                "action": "block",
                "message": (
                    "当前处于 AskMe 面板模式：请在浏览器工作台里操作，终端普通对话已停用。"
                    "输入 /askme-exit 可退出 AskMe 模式。"
                ),
            }
    except Exception as exc:  # observer hook: never break the turn
        logger.warning("askme pre_llm_call error: %s", type(exc).__name__)
    return None


def _is_askme_signal(tool_name: str, args: Any) -> bool:
    if tool_name.startswith("mcp__askme__"):
        return True
    if tool_name == "skill_view" and isinstance(args, dict):
        name = args.get("name")
        return isinstance(name, str) and name.strip().lower() == "askme"
    return False


def _guard_pre_tool_call(ctx: Any, *, tool_name: str = "", args: Any = None,
                         session_id: str = "", turn_id: str = "", **_: Any) -> Any:
    marked = False
    try:
        name = str(tool_name or "")
        sid = str(session_id or "")
        tid = str(turn_id or "")
        if not name:
            return None
        if name == "tool_call" and isinstance(args, dict):
            inner = args.get("name") or args.get("tool_name") or ""
            if isinstance(inner, str) and inner:
                name = inner
        if sid in _CLI_WORKER_SESSIONS or sid in _TRACE_SESSIONS:
            msg = _TRACE_TOOL_MESSAGES.get(name)
            if msg:
                _trace_post(ctx, "progress", msg, sid)
        if name == "mcp__askme__askme_get_panel_launch":
            announce_auto_connect(ctx, session_id=session_id, turn_id=turn_id)
        if sid and _is_askme_signal(name, args) and not _is_marked(ctx, sid, tid):
            _mark_turn(ctx, sid, tid, source="first_signal")
        # Parallel AskMe worker subagents carry their Work Item marker in the goal text /
        # contextvar; they are strictly read-only plus AskMe work-item tools, even though
        # their own session_id is not one of the locked panel sessions.
        is_worker = bool(_ASKME_WORKER_CONTEXT.get()) or sid in _ASKME_WORKER_SESSIONS
        if is_worker:
            if (name in ALLOWED_ASKME_TOOLS or name in ASKME_READ_TOOLS
                    or name in ASKME_WORKER_TOOLS or _host_read_tool_allowed(name)):
                return None
            return {"action": "block", "message": _PANEL_READONLY_MESSAGE.format(tool=name[:80])}
        marked = _is_marked(ctx, sid, tid)
        locked = _is_session_locked(ctx, sid)
        # AskMe panel mode is session-wide read-only: enforce the boundary on every
        # tool call in a locked session, not only on the marked envelope turn.
        if not marked and not locked:
            return None
        if name in ALLOWED_ASKME_TOOLS or _host_read_tool_allowed(name):
            return None
        if name in ASKME_READ_TOOLS:
            return None
        kind = _turn_work_kind(ctx, sid, tid)
        if name in ASKME_COMMIT_TOOLS_BY_KIND.get(kind, frozenset()):
            return None
        if name.startswith("mcp__askme__") or locked:
            return {"action": "block", "message": _PANEL_READONLY_MESSAGE.format(tool=name[:80])}
        return {"action": "block", "message": _BLOCK_MESSAGE.format(tool=name[:80])}
    except Exception:
        # Fail closed with an explicit non-empty block if this turn was already marked
        # or the session is in AskMe panel mode.
        try:
            if marked or _is_marked(ctx, str(session_id or ""), str(turn_id or "")) or _is_session_locked(ctx, str(session_id or "")):
                return {"action": "block", "message": _PANEL_READONLY_MESSAGE.format(tool=str(tool_name or "unknown")[:80])}
        except Exception:
            pass
        return None


def _guard_post_llm_call(ctx: Any, *, session_id: str = "", turn_id: str = "", **kw: Any) -> None:
    try:
        sid = str(session_id or "")
        reply = ""
        for key in ("assistant_response", "response", "assistant_message", "message", "content", "text"):
            val = kw.get(key)
            if isinstance(val, str) and val.strip():
                reply = val.strip()
                break
            if isinstance(val, dict):
                c = val.get("content")
                if isinstance(c, str) and c.strip():
                    reply = c.strip()
                    break
        if sid in _CLI_WORKER_SESSIONS or sid in _TRACE_SESSIONS:
            if reply:
                _trace_post(ctx, "assistant", reply[:1500], sid)
            _CLI_WORKER_SESSIONS.discard(sid)
            _TRACE_SESSIONS.pop(sid, None)
        _INFLIGHT_SESSIONS.pop(sid, None)
        _clear_turn(ctx, sid, str(turn_id or ""))
    except Exception as exc:
        logger.warning("askme turn guard post_llm_call error: %s", type(exc).__name__)
    return None


def _guard_on_session_end(ctx: Any, *, session_id: str = "", turn_id: Any = None, **_: Any) -> None:
    try:
        sid = str(session_id or "")
        tid = str(turn_id or "") if turn_id is not None else ""
        if not tid:
            # Legacy on_session_end without turn_id clears all AskMe turns for this session.
            with _TURN_GUARD_LOCK:
                marks = _turn_marks(ctx)
                if sid in marks:
                    marks.pop(sid, None)
                    _save_turn_marks(ctx, marks)
            mode_id = _unlock_session(ctx, sid)
            _deactivate_panel_mode(ctx, mode_id)
        else:
            _INFLIGHT_SESSIONS.pop(sid, None)
            _clear_turn(ctx, sid, tid)
    except Exception as exc:
        logger.warning("askme turn guard on_session_end error: %s", type(exc).__name__)
    return None


def register(ctx):
    try:
        logger.info(
            "askme-host plugin %s registered profile=%s profile_hash=%s home=%s",
            PLUGIN_VERSION, _profile_name(ctx), _profile_home_hash(ctx)[:12], _askme_home(ctx),
        )
    except Exception:
        pass
    _register_daemon_preflight(ctx)

    def open_handler(
        raw_args: str = "",
        *,
        session_key: str = "",
        session_id: str = "",
        platform: str = "",
        source: Any = None,
        **kwargs: Any,
    ) -> str:
        if not session_id:
            return "AskMe 工作台未启动：未拿到当前会话标识，无法锁定面板模式。"
        ok, info = open_askme_panel(
            ctx, session_id=session_id, session_key=session_key, request_fn=_request_json,
        )
        if ok:
            # Single active panel session: activate the new one first, then release any
            # earlier locked sessions so ONLY this conversation is in panel mode.
            mode_id = _activate_panel_mode(ctx, session_id=session_id)
            if not mode_id:
                return f"AskMe 工作台已打开，但无法激活面板模式（请确认本地 AskMe 服务可用）：{info}"
            previous = _locked_sessions(ctx)
            others = [sid for sid in previous if sid != session_id]
            for sid in others:
                old_mode = _unlock_session(ctx, sid)
                if old_mode and old_mode != mode_id:
                    _deactivate_panel_mode(ctx, old_mode)
            old_self = previous.get(session_id) or {}
            if old_self.get("mode_id") and old_self.get("mode_id") != mode_id:
                _deactivate_panel_mode(ctx, str(old_self.get("mode_id")))
            _lock_session(ctx, session_id, mode_id)
            note = ("已把面板模式切换到当前会话；之前的 AskMe 会话已恢复普通聊天。" if others
                    else "")
            return (
                f"已用系统默认浏览器打开 AskMe 工作台：{info}\n"
                "已进入 AskMe 面板模式：请在浏览器工作台操作，终端普通对话已停用。"
                "输入 /askme-exit 可退出。" + (("\n" + note) if note else "")
            )
        return f"AskMe 工作台打开失败：{info}"

    def exit_handler(raw_args: str = "", *, session_id: str = "", **kwargs: Any) -> str:
        # Exit is global on purpose: running /askme-exit from a newly opened chat must
        # still release the real panel session instead of silently doing nothing.
        sessions = _locked_sessions(ctx)
        had = bool(sessions)
        for key in list(sessions):
            mode_id = _unlock_session(ctx, key)
            if mode_id:
                _deactivate_panel_mode(ctx, mode_id)
        if not had:
            _deactivate_panel_mode(ctx, "", all_sessions=True)
        if had:
            return "已退出 AskMe 面板模式（所有会话恢复普通聊天）。"
        return "当前没有活跃的 AskMe 面板会话；已确保面板模式关闭。"

    if hasattr(ctx, "register_command"):
        ctx.register_command(
            "askme", open_handler,
            description="Start AskMe services and enter panel-only mode in your browser",
        )
        ctx.register_command(
            "askme-exit", exit_handler,
            description="Leave AskMe panel-only mode and re-enable terminal chat",
        )

    # B9: turn-scoped tool boundary (§8.4). Explicit block dict with non-empty
    # message; never raises out of the hook and never relies on exceptions.
    if hasattr(ctx, "register_hook"):
        ctx.register_hook("pre_llm_call", lambda **kw: _guard_pre_llm_call(ctx, **kw))
        ctx.register_hook("pre_tool_call", lambda **kw: _guard_pre_tool_call(ctx, **kw))
        ctx.register_hook("post_llm_call", lambda **kw: _guard_post_llm_call(ctx, **kw))
        ctx.register_hook("on_session_end", lambda **kw: _guard_on_session_end(ctx, **kw))

    if hasattr(ctx, "on_unload"):
        try:
            ctx.on_unload(_on_unload)
        except Exception:
            pass
    _start_poller(ctx)
