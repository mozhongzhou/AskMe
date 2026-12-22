# Data and privacy

English | [简体中文](data-and-privacy.zh-CN.md)

AskMe is local-first. Nothing leaves the machine unless you or a host Agent explicitly sends it, and internal development records are kept out of the public repository.

## Where data lives

The data directory defaults to `~/.askme` and can be overridden by `--home`, `ASKME_HOME`, or `[storage] data_dir`:

| Path | Contents |
|---|---|
| `data/askme.db` | SQLite database (WAL mode): workspaces, tasks, questions, answers, analyses, info nodes, work items, results, events, sessions |
| `runtime/agent.token`, `runtime/cli.token` | Runtime bearer tokens for host MCP/CLI access |
| `runtime/install.json` | Runtime discovery written by `askme serve` for integration startup scripts |
| `exports/` | Task export artifacts (Markdown/JSON) |
| `backups/` | Pre-migration SQLite backups |
| `logs/` | Local logs (if enabled) |
| `attachments/` | Reserved for attachments |
| `config.toml` | Optional configuration (see `config.example.toml`) |

Never commit, zip, or share the data directory. Runtime tokens should not appear in logs, reports, screenshots, or plugin configuration.

## Network and authentication boundaries

- The server only binds loopback hosts (`127.0.0.1`, `localhost`, `::1`) and rejects non-loopback `Host` headers.
- Mutating panel requests require a session cookie plus the CSRF header; `Origin` is checked when present.
- Local sessions are created on the loopback workbench; remote browser access uses a one-time pairing code (`askme pair`) or launch tickets issued by host tools.
- Panel session tokens are stored as SHA-256 hashes. `askme auth revoke` revokes all panel sessions. To rotate runtime tokens, stop the daemon, delete the token files under `runtime/`, and run `askme init` to regenerate them.
- Default Content Security Policy restricts scripts to same-origin (`script-src 'self'`), with no inline scripts.

## Context Packet boundaries

- The Context Packet has a character budget (`context.char_budget`, default 12000). Overflow is reported in `budgets.truncations`.
- `HIGHLY_SENSITIVE` info nodes are excluded from the Context Packet.
- Answer raw text is included only where required for analysis (`pending_analysis.raw_text` and recent answer summaries within budget) and is flagged by `data_handling.contains_raw_user_text`.
- Learning strategy instructions and engine state have their own budgets (`context.learning_strategy_instruction_budget`, `context.learning_context_state_budget`); when exceeded, AskMe truncates deterministically and records the truncation.
- Context Packet assembly is deterministic for the same state; only IDs and timestamps vary.

## Provenance and verification

The server derives provenance instead of trusting model self-reports:

- Answers from the panel are `PANEL_USER`; answers reported through MCP by a host Agent are `HOST_REPORTED_USER_INPUT`.
- Info-node content that is a verbatim substring of a referenced answer becomes `VERBATIM_QUOTE`; speculative kinds (belief, value, assumption, prediction) become `AGENT_INFERENCE` / `INFERENCE`; other analysis results become `STRUCTURED_SUMMARY`.
- Belief/value/assumption nodes are never auto-activated. Sensitivity, verification, volatility, and scope are stored with each version.
- High-impact operations (for example, export with raw user quotes) require a confirmation challenge issued to the panel. Server checks do not trust a host-reported confirmation.

## Results and exports

- Result artifacts are immutable and versioned; old versions remain available as `SUPERSEDED`.
- Task exports exclude raw user quotes by default. Enabling `include_raw_quotes` requires an explicit confirmation challenge (or panel confirmation).
- Markdown/JSON export and result Markdown localize only headings and boilerplate; user and Agent content is preserved verbatim.

## Deletion and backups

- Deleting a task from the workbench is a soft delete: it is hidden (`deleted_at`, status `ARCHIVED`), unfinished work items are cancelled, and host bindings are revoked. Export files and database rows are not automatically purged.
- Pre-migration backups are created automatically before applying pending migrations; `backup.keep_last` controls retention.
- `askme doctor` verifies projection/event/checkpoint consistency without modifying data.
- Because a full local data directory is the user's responsibility, deleting `~/.askme` (with the daemon stopped) removes all local AskMe data, including tokens and exports.

## Reporting and release checks

Run `uv run python scripts/privacy_scan.py` before publishing. By default it scans all non-ignored workspace files (tracked files plus untracked files not excluded by `.gitignore`) for forbidden credential/data files, internal artifacts, machine paths, and local private words (configured in an untracked `.privacy-words.local` file that must never be committed); pass `--tracked` to scan only the git index. Because internal records are gitignored, verify `git status --ignored` and never force-add them.