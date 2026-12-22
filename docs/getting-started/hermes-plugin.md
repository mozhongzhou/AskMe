# Hermes plugin

The optional Hermes plugin connects a Hermes profile to the AskMe workbench. AskMe works without Hermes through the standalone web workbench and MCP; install the plugin only if you want `/askme` and Hermes-side work-item handling.

## What it provides

- Two exact commands: `/askme` (start AskMe if needed, open the workbench in the default browser, enter panel-only mode, and bind the current Hermes session) and `/askme-exit` (leave panel-only mode and release bindings).
- A panel-mode lease with a 20-second heartbeat. If Hermes crashes or exits, the lease expires and the web panel locks (HTTP 423) instead of accepting answers with nobody analyzing them.
- A background poller that detects `OPENING`, `ANALYSIS`, and `RESULT` work items for bound tasks and injects them into the Hermes session.
- Tool boundaries during work-item handling: read-only and memory tools (file reads, search, recall/reflect) are allowed; writes, shell execution, and other side effects are blocked. The plugin does not change unrelated Hermes plugins, models, auth, or MCP settings.
- Optional background worker pool for parallel processing of multiple pending work items (`ASKME_MAX_WORKERS`, default 3; includes the main session).

Plugin version is defined in `plugin/askme_host/plugin.yaml` and `PLUGIN_VERSION` in `plugin/askme_host/__init__.py`; they must match. The shared skill lives in `skills/askme/SKILL.md`.

## Installation

1. Copy `plugin/askme_host/` to `<hermes-data-dir>/profiles/<profile>/plugins/askme-host/` (the directory name **must** be `askme-host`).
2. Copy `skills/askme/` to `<hermes-data-dir>/profiles/<profile>/skills/askme/`.
3. Merge only these keys into `profiles/<profile>/config.yaml`:

```yaml
plugins:
  enabled:
    - askme-host
  entries:
    askme-host:
      allow_gateway_injection: true

mcp_servers:
  askme:
    command: <repo>/.venv/Scripts/python.exe   # POSIX: <repo>/.venv/bin/python
    args: ["-m", "askme.cli", "mcp-stdio"]
    env:
      ASKME_HOME: <home>/.askme
      PYTHONUTF8: "1"
    cwd: <repo>
    enabled: true
    connect_timeout: 90.0
```

4. Restart the Hermes gateway through your usual mechanism and check `profiles/<profile>/logs/agent.log` for `askme-host plugin <version> registered`.

Detailed step-by-step commands and an acceptance checklist are in [deployment.md](deployment.md).

## Usage

1. In a Hermes chat, send exactly `/askme` (natural-language phrases are intentionally not commands). AskMe starts if necessary, opens `http://127.0.0.1:18741/`, enters panel-only mode, and binds the Hermes session to tasks you use in the workbench.
2. Work in the web workbench. Terminal chat is suppressed while panel-only mode is active.
3. When an answer or result request creates a work item, the plugin wakes the Hermes session (or a worker) with the work-item envelope. The Agent reads the Context Packet, follows `questioning_method_instruction`, `learning_strategy.instruction`, and the language directive, and submits structured results through AskMe MCP tools.
4. Send `/askme-exit` to leave panel-only mode and release the lease and bindings.

## Work items and concurrency

- One Hermes session can serve multiple tasks; work items are injected serially into the main session.
- Extra pending work items may be handled by background CLI workers up to `ASKME_MAX_WORKERS` (including the main session). A worker that exits without submitting releases the work item for redelivery.
- A work item whose analysis fails with `STALE_REVISION`, `STALE_BRANCH_REVISION`, or `STALE_QUESTION_REVISION` must be retried after re-reading the Context Packet. The skill documents this rule; the server does not silently overwrite newer state.
- If the Agent is disconnected, the panel still queues work items; they are delivered after `/askme` reconnects.

## Configuration reference

| Setting | Where | Meaning |
|---|---|---|
| `plugins.enabled` | Hermes `config.yaml` | Must include `askme-host` |
| `plugins.entries.askme-host.allow_gateway_injection` | Hermes `config.yaml` | Must be `true` for work-item injection |
| `mcp_servers.askme` | Hermes `config.yaml` | Stdio bridge used by the Agent |
| `ASKME_HOME` | MCP server env | AskMe data directory (default `~/.askme`) |
| `PYTHONUTF8=1` | MCP server env | Recommended everywhere; required on Windows |
| `ASKME_MAX_WORKERS` | Hermes process env | Maximum concurrent workers (default 3) |

## Troubleshooting

- **`/askme` does nothing** — reload the gateway; verify directory name `askme-host`, `plugins.enabled`, `allow_gateway_injection: true`, and the skill directory. Only the exact `/askme` command triggers it.
- **Panel locked / HTTP 423** — no active panel lease. Send `/askme` again; the lease expires after 20 seconds without heartbeats.
- **MCP errors** — check the Python path in `command`, `cwd`, `ASKME_HOME`, and `PYTHONUTF8`. Start `askme serve` manually to separate daemon issues from plugin issues.
- **Work items stay queued** — confirm the task has an active host binding (Connect Agent in the workbench), the session is in panel-only mode, and the plugin log shows the poller running.
- **Plugin edits do not take effect** — restart the Hermes gateway. AskMe server edits only need a daemon restart.

## Uninstall

Remove the copied plugin and skill directories, remove the `askme-host` entries from `config.yaml` (keep other plugins and MCP servers), and restart the gateway. AskMe data under `ASKME_HOME` is independent and is not removed.