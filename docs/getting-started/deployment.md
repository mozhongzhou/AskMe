# Deployment guide (for LLM / automation agents)

English | [简体中文](deployment.zh-CN.md)

> Goal: deploy the AskMe service, the optional Hermes plugin, and optional Claude Code/Codex or generic MCP access from scratch, without guessing and without touching unrelated host configuration.
>
> Read this file first and follow it in order. Placeholders: `<REPO>` (AskMe repository path), `<HOME>` (user home), `<HERMES_DATA_DIR>` (Hermes data directory), `<PROFILE>` (Hermes profile name). Replace them at execution time and never write real local paths into committed files.

## 0. Repository map

| Path | Purpose |
|---|---|
| `src/askme/` | AskMe server: FastAPI HTTP API, static workbench, MCP stdio bridge, SQLite |
| `plugin/askme_host/` | Optional Hermes plugin: `/askme`, panel mode, work-item injection, tool boundaries |
| `skills/askme/SKILL.md` | Shared collaboration skill (single source of truth; synchronized to integrations) |
| `integrations/claude-code/askme/` | Optional Claude Code plugin package (MCP + skill + hooks + monitor) |
| `integrations/codex/askme/` | Optional Codex plugin package (MCP + skill) |
| `schemas/`, `migrations/`, `policies/` | Contracts, SQLite migrations, policy packs |
| `docs/README.md` | Documentation index |
| `scripts/privacy_scan.py`, `scripts/check_i18n.py`, `scripts/docs_check.py` | Pre-release and consistency gates |

Prerequisites: Python ≥ 3.12 and [uv](https://docs.astral.sh/uv/). The frontend is zero-build (plain JS/CSS). Hermes is optional; the steps below install it if present.

## 1. Install dependencies and verify the version

```bash
cd <REPO>
uv sync --extra dev
uv run askme --version
# Expected: the version in pyproject.toml (currently 0.3.0-rc.1)
```

Optional self-check:

```bash
uv run pytest -o addopts="" -q
uv run python scripts/privacy_scan.py
uv run python scripts/check_i18n.py
uv run python scripts/docs_check.py
```

## 2. Initialize and start AskMe

The data directory defaults to `~/.askme` (Windows: `C:\Users\<you>\.askme`). Override with `--home` or `ASKME_HOME`. The server listens on `127.0.0.1:18741` by default.

```bash
uv run askme init
uv run askme serve        # foreground; the Hermes plugin can also start it
```

Verify from another terminal:

```bash
curl http://127.0.0.1:18741/healthz
# Expected: {"status":"ok","version":"<version>","service":"askme"}
```

Useful commands: `uv run askme status`, `uv run askme stop`, `uv run askme doctor`, `uv run askme auth revoke`. Port and data directory can be changed in `<ASKME_HOME>/config.toml` (see `config.example.toml`).

## 3. Deploy the Hermes plugin (optional)

Hermes data directory: on Windows typically `%LOCALAPPDATA%\hermes`; on other platforms use your Hermes installation directory. It is written as `<HERMES_DATA_DIR>` below.

### 3.1 Copy the plugin and skill

```text
<REPO>/plugin/askme_host/   ->  <HERMES_DATA_DIR>/profiles/<PROFILE>/plugins/askme-host/
<REPO>/skills/askme/        ->  <HERMES_DATA_DIR>/profiles/<PROFILE>/skills/askme/
```

The plugin directory name must be **`askme-host`** (hyphenated, matching `name: askme-host` in `plugin.yaml`). The entry point is `__init__.py` plus `plugin.yaml`.

### 3.2 Merge `profiles/<PROFILE>/config.yaml`

Merge only the keys below; do not overwrite models, auth, other plugins, other MCP servers, or `plugins.isolation`.

```yaml
plugins:
  enabled:
    - askme-host            # add to the existing list; keep other entries
  entries:
    askme-host:
      allow_gateway_injection: true   # required for work-item injection

mcp_servers:
  askme:
    command: <REPO>/.venv/Scripts/python.exe     # POSIX: <REPO>/.venv/bin/python
    args:
      - -m
      - askme.cli
      - mcp-stdio
    env:
      ASKME_HOME: <HOME>/.askme
      PYTHONUTF8: "1"         # required on Windows for non-ASCII stdout
    cwd: <REPO>
    enabled: true
    connect_timeout: 90.0
```

If `<REPO>` contains spaces, quote the command/path according to your Hermes configuration rules.

### 3.3 Reload the Hermes gateway and verify registration

Restart the gateway using your normal Hermes mechanism (desktop System → Restart gateway, or the Hermes CLI). Do not change unrelated settings.

Check `profiles/<PROFILE>/logs/agent.log` for a line like:

```text
askme-host plugin <plugin-version> registered profile=<PROFILE> profile_hash=...
```

The plugin version is defined in `plugin/askme_host/plugin.yaml` and must match `PLUGIN_VERSION` in `plugin/askme_host/__init__.py` (checked by `scripts/docs_check.py`). If the line is absent, verify the directory name, `plugins.enabled`, `allow_gateway_injection`, and the skill location.

### 3.4 Verify commands

In a new Hermes session, send the exact command:

```text
/askme
```

Expected: the default browser opens `http://127.0.0.1:18741/`, the session enters panel-only mode, and the workbench binds to this session. Send `/askme-exit` to leave panel mode (the panel locks; the 20-second lease expires without heartbeats). See [hermes-plugin.md](hermes-plugin.md) for details and troubleshooting.

## 4. Optional: Codex / Claude Code / generic MCP

- **Codex**: use `integrations/codex/askme/`, or register MCP manually:

  ```bash
  codex mcp add askme -- python "<REPO>/integrations/codex/askme/scripts/askme_mcp.py"
  ```

- **Claude Code**: load the plugin package:

  ```bash
  claude --plugin-dir "<REPO>/integrations/claude-code/askme"
  claude plugin validate "<REPO>/integrations/claude-code/askme"
  ```

- **Any MCP host**: configure the stdio server (20 exposed tools):

  ```json
  {
    "mcpServers": {
      "askme": {
        "command": "<REPO>/.venv/Scripts/python.exe",
        "args": ["-m", "askme.cli", "mcp-stdio"],
        "cwd": "<REPO>",
        "env": {"ASKME_HOME": "<HOME>/.askme", "PYTHONUTF8": "1"}
      }
    }
  }
  ```

- **Raw MCP smoke check** (daemon running): send three JSON-RPC lines to `askme mcp-stdio` stdin — `initialize`, `notifications/initialized`, `tools/list` — and expect `askme_*` tools with no errors.

See [other-agents.md](other-agents.md) for the shared Host protocol (`askme_host_open_panel`, `askme_host_next_work_item`, `askme_host_close_panel`).

## 5. 30-second acceptance checklist

- [ ] `uv run askme --version` matches `pyproject.toml` (currently `0.3.0-rc.1`)
- [ ] `GET /healthz` returns `status: ok` and the same version
- [ ] `profiles/<PROFILE>/logs/agent.log` contains `askme-host plugin <version> registered ...`
- [ ] Hermes `/askme` opens the workbench and enters panel mode; `/askme-exit` locks it and restores terminal chat
- [ ] In the panel: create a task → click the core question to set the default questioning method → click Start asking → the Agent generates the first questions
- [ ] `uv run python scripts/privacy_scan.py`, `scripts/check_i18n.py`, and `scripts/docs_check.py` pass

## 6. Troubleshooting

1. **`/askme` does nothing** — gateway not reloaded; plugin directory not named `askme-host`; `plugins.enabled` or `allow_gateway_injection: true` missing; skill not installed under `profiles/<PROFILE>/skills/askme/`.
2. **Panel shows locked / HTTP 423** — no active panel lease. Run `/askme` again; the 20-second lease expires without heartbeats. Generic hosts use a 12-hour lease renewed by the Agent.
3. **MCP connection fails** — confirm the Python path, `cwd`, `PYTHONUTF8=1`, and that the daemon is running (or allow the plugin to start it).
4. **Port already in use** — check `uv run askme status` / `uv run askme stop`, or change `[server] port` in `<ASKME_HOME>/config.toml`.
5. **Plugin/code changes not taking effect** — restart the AskMe daemon for server changes; restart the Hermes gateway to reload plugin code.
6. **Security red lines** — never copy `.env`, `auth.json`, or the whole profile; never print or commit tokens, databases, or `~/.askme`; never modify `plugins.isolation` or unrelated plugin/MCP/model/auth settings.

## 7. Language and contribution notes

- Workbench UI: key-based dictionaries (`src/askme/web/i18n/en.json`, `zh-CN.json`). Language detection: `?lang=` > `localStorage["askme.lang"]` > `navigator.language` > `en`. There is no runtime DOM scanning; add new strings through `t()` or `data-i18n*` and run `uv run python scripts/check_i18n.py`.
- Host Agent output language: follow `output_language` and `language_directive` in the Context Packet and `skills/askme/SKILL.md`; do not default to Chinese and never translate user text.
- After code changes run the full test suite and privacy scan; after schema/event/MCP/Context Packet changes update `schemas/`, migrations, and tests (see `CONTRIBUTING.md`).
- Documentation index: `docs/README.md`; changelog: `CHANGELOG.md`.