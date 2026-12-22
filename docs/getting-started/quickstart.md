# Quick start

English | [简体中文](quickstart.zh-CN.md)

This guide gets AskMe running locally and takes you through one task. For a full deployment with the Hermes plugin, see [deployment.md](deployment.md).

## Requirements

- Python ≥ 3.12
- [uv](https://docs.astral.sh/uv/)
- Optional: Node.js ≥ 20 for development checks (JavaScript syntax and i18n runtime tests); the optional real-browser UI smoke (`tests/ui/run_i18n_smoke.py`) requires Node.js ≥ 22
- Optional: a host Agent (Hermes, Claude Code, Codex, or any MCP client). The workbench can create tasks and receive answers without one, but an Agent generates opening questions, analyses, and results.

## Install and run

```bash
git clone <repo-url> AskMe
cd AskMe
uv sync --extra dev

uv run askme init     # creates the data directory, SQLite DB, and runtime tokens
uv run askme serve    # foreground local daemon on 127.0.0.1:18741
```

Verify the service from another terminal:

```bash
curl http://127.0.0.1:18741/healthz
```

The response contains `"status": "ok"` and the current version.

Data is stored in `~/.askme` by default. Override it with `--home <dir>`, `ASKME_HOME`, or `[storage] data_dir` in `config.toml`. See `config.example.toml` for all supported keys.

### Wheel install

```bash
uv build
uv pip install dist/askme-0.3.0rc1-py3-none-any.whl
askme init
askme serve
```

The wheel bundles `schemas/`, `migrations/`, and `policies/` under `askme/_data/`, installs all runtime dependencies (including FastAPI and uvicorn), and ships the web assets, so `askme serve` and `askme mcp-stdio` work without a source checkout. On a fresh machine with no virtual environment, create one first with `uv venv` (or `python -m venv .venv`) before installing. `skills/`, `plugin/`, and `integrations/` are not part of the wheel; copy them from a source checkout.

## First task in the workbench

1. Open <http://127.0.0.1:18741/>. The panel establishes a local session automatically and opens the most recent task (or an empty workspace list).
2. Click **New**. Choose a task mode:
   - **Handoff** — for decisions, plans, drafts, and design work; produces an execution handoff package.
   - **Coach** — for learning from material; provides a material box. Paste text, upload a `.pdf`, enter a local `.pdf`/`.txt`/`.md` path, or provide a link.
   - Pick a workspace (default categories: Planning projects, Learning coach, Creation & writing, Life decisions, Other), or create your own.
3. The graph initially shows only the core question. Click it and set the default questioning method:
   - Built-in method for the task mode (`handoff` or `coach`), or **Custom** with your own instruction (≤2000 characters).
   - Click **Start asking**. AskMe queues one `OPENING` work item.
4. With a host Agent connected, the Agent reads the Context Packet, generates the first batch, and the server activates the questions. Without an Agent, the graph shows the waiting state; connect one under **Connect Agent**.
5. Open an active question node to answer:
   - Pick a suggested option (click again to cancel) or type your own answer. Typing switches the answer to free text.
   - Submit answer, skip, mark unsure, or mark “didn’t understand”. Drafts are kept per question for the current page session.
6. The graph shows a “Collaborating Agent is thinking” node while the analysis work item is pending. Once the Agent commits an `AnalysisDelta`, the thinking node disappears and info nodes appear.
7. Follow-up questions are added automatically as candidates are expanded (up to the configured open-question limit). Select or defer directions when needed.
8. Click **Generate final result**. AskMe waits for pending analyses, freezes a snapshot, and queues a `RESULT` work item. When ready, view the ten sections, compare version history, and download Markdown/JSON.

Switching UI language: use the language button in the top bar or append `?lang=en` / `?lang=zh-CN`. The choice is remembered in `localStorage["askme.lang"]`; with no choice, AskMe follows the browser language and falls back to English.

## Connect an Agent

- **MCP stdio**: configure `uv run askme mcp-stdio` (or an installed `askme mcp-stdio`) in your MCP client. See [other-agents.md](other-agents.md).
- **Hermes**: install the optional plugin and skill. See [hermes-plugin.md](hermes-plugin.md).
- **Claude Code / Codex**: use the plugin packages under `integrations/`.

## Useful commands

```bash
uv run askme status
uv run askme stop
uv run askme doctor
uv run askme pair                 # one-time pairing code for another local browser
uv run askme auth revoke          # revoke all panel sessions
uv run askme context show --help
uv run askme export --help
```

## Next steps

- [Workbench guide](../user-guide/workbench.md)
- [Task modes](../user-guide/modes.md)
- [Learning strategies](../user-guide/learning-strategies.md)
- [Results and exports](../user-guide/results-and-exports.md)
- [FAQ](../user-guide/faq.md)