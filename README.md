# AskMe

**A host-agnostic interview engine with a standalone web workbench — ask better questions, keep the trace, grow a knowledge graph.**

English | [简体中文](README.zh-CN.md)

AskMe is a local-first engine for deep, structured interviews. It does **not** call an LLM itself. Instead it turns “what to ask, why ask it, what was answered, and what followed” into validated domain state, and lets any host Agent (Hermes, Claude Code, Codex, an IDE agent, or your own agent) produce analysis and follow-up questions through MCP or the Host Bridge. The result is an explorable question-and-answer graph with provenance, versioning, and exports.

> The AskMe server is deterministic: persistence, state machines, schema validation, Context Packet assembly, graph projection, result versioning, and access boundaries. Reasoning and generation belong to the host Agent.

## Highlights

- **Bilingual, key-based workbench UI** — English and Simplified Chinese dictionaries with explicit `t()` calls and `data-i18n*` attributes (no runtime DOM text scanning). Language detection: `?lang=` > `localStorage["askme.lang"]` > `navigator.language` > `en`; Chinese locales map to `zh-CN`, everything else to `en`. UI language is independent of content language: user text and host-agent output are never machine-translated.
- **Standalone web workbench** — `http://127.0.0.1:18741/` opens directly with a local session; no embedded host panel is required. The graph uses a root-centered radial tree layout with hover spotlight, zoom/pan, a spacing slider, and collapsible side panels.
- **Task modes** — *Handoff* (谋定型) produces an execution handoff package; *Coach* (教练型) produces a learning diagnosis report from user-provided material (paste text, upload a `.pdf`, point to a local `.pdf`/`.txt`/`.md` path, or provide a URL).
- **Two-stage opening** — new tasks contain only the core question. Set a default questioning method on the core question, click **Start asking**, and the server queues a single `OPENING` work item. The collaborating Agent generates the first batch from the Context Packet; the server activates the questions and completes the work item.
- **Adaptive questioning methods** — one built-in method per task mode (`handoff` / `coach`) plus `custom` user instructions (up to 2000 characters). Legacy method keys are canonicalized automatically.
- **Graph interview** — core question → opening questions → information nodes → follow-up questions. Information nodes carry origin, verification, sensitivity, and version history. Pending analysis appears as a “Collaborating Agent is thinking” node with live status.
- **Parallel branches** — multi-branch mode is enabled by default; at most one `ACTIVE` question exists per branch, while branches can proceed in parallel. Answers may be submitted before an earlier analysis finishes; analyses commit independently.
- **Sixteen learning strategies + composable enhancers** — each strategy has metadata, an Agent instruction, and a deterministic engine (prerequisites, mastery thresholds, scaffolding levels, spaced review scheduling, error tags, and more). Up to three enhancers can be combined with a primary strategy. The Hermes plugin can also request an AI strategy recommendation.
- **Structured write-back** — answers are stored first and analyzed second. Hosts submit schema-validated `AnalysisDelta` documents; every substantive answer requires exactly one `DERIVED_SUMMARY` info node (one sentence, ≤120 characters, no line breaks). `SKIP` creates no node; `UNSURE` creates one `UNKNOWN` knowledge-gap node; `DONT_UNDERSTAND` records an explanation without a gap node.
- **Immutable results and exports** — results wait for pending analyses, freeze a snapshot, and produce versioned immutable artifacts with ten sections. Old versions are never overwritten. Markdown/JSON exports exclude raw user quotes by default; including them requires an explicit confirmation challenge (or a panel confirmation). Markdown headings follow a `lang` parameter without translating user content.
- **Host-agnostic integration** — 33 MCP tool contracts, 20 exposed at runtime; a thin MCP stdio bridge; a Host Bridge with work items, outbox, bindings, and panel leases. Optional Hermes plugin (`/askme`, `/askme-exit`) and Claude Code / Codex integration packages share one skill source with an automated consistency check.
- **Local-first and private** — binds to loopback only, uses a single SQLite database with WAL, stores runtime tokens under the data directory, and never commits user data. Internal development records live in a gitignored directory.

## Quick start

Requirements: Python ≥ 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/mozhongzhou/AskMe AskMe
cd AskMe
uv sync --extra dev

# Initialize the local data directory (default ~/.askme) and database
uv run askme init

# Start the local workbench server (foreground)
uv run askme serve
```

Open <http://127.0.0.1:18741/> and create a task. Data lives in `~/.askme` by default (override with `--home` or `ASKME_HOME`).

### Install from a wheel

```bash
uv build                       # dist/askme-0.3.0rc1-py3-none-any.whl (bundles schemas, migrations, policies)
uv pip install dist/askme-0.3.0rc1-py3-none-any.whl
askme init
askme serve
```

The wheel installs all runtime dependencies (including FastAPI and uvicorn), so `askme serve` and MCP daemon autostart work from a plain install with no extra flags. On a fresh machine with no virtual environment, create one first with `uv venv` (or `python -m venv .venv`) before installing. The wheel does not include `skills/`, `plugin/`, or `integrations/`; copy those from a source checkout if you want the Hermes plugin or the Claude Code / Codex packages.

An installed wheel can also act directly as an MCP stdio server (`askme mcp-stdio`) for Hermes, Claude Code, Codex, or any MCP-capable agent.

Common commands:

```bash
uv run askme --version
uv run askme status          # Show daemon status
uv run askme stop            # Stop the daemon started by this CLI
uv run askme pair            # Create a one-time pairing code for another browser
uv run askme auth revoke     # Revoke all panel sessions
uv run askme doctor          # Verify projection/event/checkpoint consistency
uv run askme context show --help
uv run askme export --help
uv run askme mcp-stdio       # MCP stdio bridge (20 exposed tools)
```

## Connect a host Agent

- **MCP stdio (any MCP client)** — configure `askme mcp-stdio` as an MCP server. See [docs/getting-started/other-agents.md](docs/getting-started/other-agents.md).
- **Host Bridge + Work Items** — the Panel creates `OPENING`, `ANALYSIS`, and `RESULT` work items with outbox records. Hosts bind to a task, pull or receive work items, read the Context Packet, and submit structured results. Schemas live in `schemas/`.
- **Hermes (optional)** — `plugin/askme_host/` plus `skills/askme/` provide exact `/askme` and `/askme-exit` commands, panel-only mode with a 20-second lease, work-item injection, and tool boundaries. Hermes is not required to use AskMe. See [docs/getting-started/hermes-plugin.md](docs/getting-started/hermes-plugin.md).
- **Claude Code / Codex (optional)** — plugin packages under `integrations/claude-code/askme/` and `integrations/codex/askme/`. Both include MCP configuration and a copy of `skills/askme/SKILL.md`; copies are verified in CI.

The shared skill defines the collaboration loop: open the panel, read the Context Packet for a work item, follow its `questioning_method_instruction` and `learning_strategy.instruction`, and respect `output_language` / `language_directive` (the Agent writes in the user's dominant language; these instructions also contain Chinese, which must not change the output language).

## Core concepts

| Concept | Meaning |
|---|---|
| Task | One interview centered on a core question; supports handoff and coach modes |
| QuestionNode | Question node (`QUEUED` / `ACTIVE` / `ANSWERED` / `CLOSED`) with its own `questioning_method` |
| Answer | The user's original text, stored first; not automatically an analysis conclusion |
| AnalysisDelta | Host-submitted structured analysis increment; validated against schema and domain rules |
| InfoNode | Information derived from analysis, with origin, scope, sensitivity, verification, and versions |
| CandidateSet | Follow-up question candidates; selected candidates become question nodes |
| Context Packet | Budgeted, sensitivity-filtered context assembled for the host Agent |
| Work Item | `OPENING`, `ANALYSIS`, or `RESULT` request delivered to the host |
| Result Request / Artifact | Immutable, versioned final output (handoff package or learning diagnosis report) |

### Task modes and questioning methods

- **Handoff (谋定型)** — default method `handoff`; produces an execution handoff package.
- **Coach (教练型)** — default method `coach`; requires learning material; produces a learning diagnosis report.
- **Custom** — optional user instruction (≤2000 characters), stored in task settings. It only decides *how* to ask; it cannot override output schemas, provenance rules, or safety constraints.
- Legacy method keys (`opinion`, `concept`, `decision`, `design`, `exploration`, `general`, and others) map to the current mode's built-in method. See [docs/user-guide/questioning-methods.md](docs/user-guide/questioning-methods.md).

### Concurrency

- **Supported** — multiple branches can each have an `ACTIVE` question; answers can be submitted while another analysis is pending; analyses commit independently per answer/question/branch revision.
- **Not supported** — answering the same question again while its analysis is pending; two writes with the same `expected_revision` (one succeeds, the other receives `STALE_REVISION`). Multi-branch tasks written under a disabled feature flag become `LEGACY_READ_ONLY` until explicitly reconciled.

## Data and privacy

- Listens on `127.0.0.1` by default; local session endpoints only accept loopback origins. Do not expose the port to a public network.
- The data directory (`~/.askme` by default) contains the SQLite database, exports, backups, logs, and runtime tokens; never commit or share it.
- Export Markdown/JSON omits raw user quotes unless `include_raw_quotes` is explicitly enabled and confirmed.
- Run the pre-release scanner before publishing:

```bash
uv run python scripts/privacy_scan.py
```

## Development

```bash
uv sync --extra dev
uv run pytest -o addopts="" -q
uv run python scripts/privacy_scan.py
uv run python scripts/check_i18n.py
uv run python scripts/docs_check.py
for f in src/askme/web/i18n/runtime.js src/askme/web/workbench-graph-core.js \
         src/askme/web/workbench-results.js src/askme/web/workbench-learning.js \
         src/askme/web/workbench-math.js src/askme/web/workbench.js; do
  node --check "$f"
done
```

- Documentation index: [docs/README.md](docs/README.md)
- Contributing rules and checks: [CONTRIBUTING.md](CONTRIBUTING.md)
- Security policy: [SECURITY.md](SECURITY.md)
- Changelog: [CHANGELOG.md](CHANGELOG.md)
- Third-party notices: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
- Agent entry point: [AGENTS.md](AGENTS.md)

### Repository layout

```text
src/askme/          Core service, application services, HTTP/MCP adapters, web workbench
plugin/askme_host/  Optional Hermes Host Bridge plugin
skills/askme/       Shared collaboration skill (single source of truth)
integrations/       Optional Claude Code and Codex plugin packages
schemas/            JSON Schemas and machine-readable MCP tool catalog
migrations/         SQLite migrations
policies/           Policy-pack manifests and instructions
examples/           Schema examples and fixtures
tests/              Contract, integration, unit, E2E, and UI smoke scripts
docs/               Current documentation (start at docs/README.md)
scripts/            Privacy, i18n, docs, and KaTeX checks
```

## Status

- Current version: **0.3.0-rc.1** (pre-release; 0.y.z means public APIs may still change).
- See [CHANGELOG.md](CHANGELOG.md) for history. Historical entries record behavior at the time; current behavior is defined by the code and current documentation.

## License

[PolyForm Noncommercial License 1.0.0](LICENSE) — source-available, non-commercial use only; copyright mozhongzhou. This is **not** an OSI-approved open-source license. Third-party components (KaTeX, KaTeX-Agent-Skill, and others) retain their own licenses; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).